# SouIFC: controle de acesso veicular

Protótipo de uma arquitetura distribuída em microsserviços para abrir e gerenciar as cancelas de um câmpus, integrada a uma simulação da plataforma institucional SouIFC do Instituto Federal Catarinense.

A leitura da placa não decide nada sozinha. Quem decide é um conjunto de serviços, cada um responsável por um domínio (pessoas, veículos, autorização, auditoria, sincronização e movimentação na guarita), com banco de dados próprio. Na unidade, um agente de borda mantém uma réplica local das regras e dos veículos e continua decidindo quando os serviços centrais ou a rede ficam indisponíveis.

## Arquitetura

Oito processos independentes e sete bancos, nenhum compartilhado.

| Processo | Porta | Banco exclusivo | Responsabilidade |
|---|---|---|---|
| identity-service | 8001 | `dados/identity.db` (SQLite) | Autenticar pessoas e emitir JWT |
| vehicle-service | 8002 | `dados/vehicle.db` (SQLite) | Cadastro de veículos e vínculo com o titular |
| authorization-service | 8003 | `dados/authz.db` (SQLite) | Decidir se o veículo pode entrar (regras RN1 a RN6) |
| audit-service | 8004 | `dados/audit.db` (SQLite) | Trilha de auditoria, apenas anexação |
| sync-service | 8005 | `dados/sync.db` (SQLite) | Versões e convergência das réplicas |
| edge-agent | 8006 | `dados/edge_cache.db` (SQLite) | Decisão na borda, com ou sem rede |
| movement-service | 8007 | MySQL `souifc_movement` | Faixas, passagens, inserção manual, veículos no câmpus |
| portal | 8080 | nenhum | Interface web (BFF) |

```
            ┌──────────────────── plataforma central ────────────────────┐
            │ identity  vehicle  authorization  audit  sync  movement    │
            │  :8001     :8002      :8003       :8004  :8005  :8007      │
            │    │         │          │           │      │      │        │
            │  .db       .db        .db         .db    .db    MySQL      │
            └───────────────────────────┬────────────────────────────────┘
                                        │ MQTT (Mosquitto)
            ┌───────────────────────────┴──── borda (unidade) ───────────┐
            │  percepção (câmera)  →  edge-agent :8006  →  cancela       │
            │                          edge_cache.db                     │
            └────────────────────────────────────────────────────────────┘
                     portal :8080 conversa com todos por HTTP
```

### Princípios

1. **Banco por serviço.** Nenhum serviço abre o banco de outro. Dado alheio chega pela interface HTTP do dono ou por réplica local atualizada por eventos.
2. **Sem chave estrangeira entre serviços.** Referências entre domínios são UUIDs opacos (por exemplo, `veiculos.titular_uuid`).
3. **A borda não depende do centro.** O Edge Agent só tem o próprio `edge_cache.db`; com o Authorization Service fora do ar, ele decide pela réplica local.

### Mecanismos

| Mecanismo | Onde |
|---|---|
| Regras de acesso em módulo puro, usado pelo Authorization e pelo Edge Agent | `comum/regras.py` |
| Outbox: estado e evento gravados na mesma transação | `comum/eventos.py` |
| Consumo idempotente por `evento_id` e versão | `comum/eventos.py` (`ConsumidorIdempotente`) |
| Disjuntor (fechado, aberto, meio-aberto) | `edge/edge_agent/disjuntor.py` |
| Réplica de leitura dos veículos | `authorization_service`, `edge_agent` |
| Composição de dados pelo portal, no lugar do JOIN | `portal/clientes.py` |
| JWT validado localmente, por assinatura | `comum/seguranca.py` |
| Rastreabilidade por `correlacao_id` entre os bancos | todos os serviços; `ferramentas/reconstruir_cadeia.py` |

### Regras de acesso

Avaliadas em ordem; a primeira violação interrompe a decisão.

1. **RN1**: o veículo existe e está ativo.
2. **RN2**: não há suspensão administrativa em vigor.
3. **RN3**: a validade temporal (visitante) não expirou.
4. **RN4**: o veículo está autorizado na unidade.
5. **RN5**: a passagem está dentro do horário da unidade.
6. **RN6**: acesso concedido, com titular, perfil e cargo.

### Comunicação

HTTP síncrono quando a resposta é condição para prosseguir; MQTT assíncrono para eventos e comandos.

| Tópico | Produtor → consumidor |
|---|---|
| `souifc/{unidade}/percepcao/placa` | percepção ou inserção manual → edge-agent |
| `souifc/{unidade}/percepcao/estado` | percepção → interface (Last Will) |
| `souifc/{unidade}/cancela/comando` | edge-agent → atuador, portal |
| `souifc/eventos/vehicle/*` | vehicle → authorization, edge-agent, audit |
| `souifc/eventos/authz/decisao` | authorization, edge-agent → audit, sync |
| `souifc/eventos/authz/politica` | authorization → edge-agent, audit |
| `souifc/eventos/movement/*` | movement → audit |

Comandos de cancela são publicados com `retain=False`: uma mensagem retida abriria a cancela sozinha a cada reconexão do atuador.

## Requisitos

- Python 3.10 ou superior
- Docker (para o MySQL do movement-service; opcionalmente para todo o sistema)
- Broker MQTT Mosquitto na porta 1883 (local ou pelo `docker compose`)

## Como rodar

### Execução local

```bash
pip install -r requirements.txt
cp .env.example .env                 # credenciais de teste

mosquitto -c mosquitto.conf -v       # terminal 1: broker (ou: docker compose up -d mosquitto)
docker compose up -d mysql           # banco do movement-service, porta 3308
python run_all.py                    # terminal 2: os oito processos
python init_dados.py                 # terminal 3: usuários, veículos e faixas de exemplo
```

Portal em `http://localhost:8080`. Contratos OpenAPI de cada serviço em `http://localhost:800X/docs`.

`run_all.py` avisa se alguma porta já estiver ocupada por uma execução anterior. `Ctrl+C` encerra todos os processos.

### Tudo em Docker

```bash
cp .env.example .env
docker compose up -d --build
docker compose exec \
  -e VEHICLE_URL=http://vehicle-service:8002 -e IDENTITY_URL=http://identity-service:8001 \
  -e MOVEMENT_URL=http://movement-service:8007 -e AUTHZ_URL=http://authorization-service:8003 \
  -e EDGE_URL=http://edge-agent:8006 identity-service python init_dados.py
```

Cada serviço recebe o próprio volume de dados. Se já houver um Mosquitto na 1883, publique o broker do compose em outra porta: `MQTT_HOST_PORT=1884 docker compose up -d`.

### Usuários de teste

| Perfil | Matrícula | Senha | O que vê |
|---|---|---|---|
| Administrador | `0000001` | `123456` | Tudo: guarita, decisões, veículos, pessoas, auditoria, arquitetura, configurações |
| Vigilante | `3000001` | `123456` | Guarita (Entrada 01 e Saída 01), veículos no câmpus, decisões |
| Servidor | `2021001` | `123456` | Meus veículos, meus acessos |
| Aluno | `2021003` | `123456` | Meus veículos, meus acessos |

As credenciais e as senhas do `.env.example` servem apenas para teste local.

## Como usar

- **Injeção pelo portal.** Em Guarita, digite uma placa e simule a chegada do veículo. O evento entra no mesmo tópico que a câmera usaria e o Edge Agent decide de verdade, sem depender do reconhecimento de placas. É o modo indicado para testar a arquitetura.
- **Entrada e saída manual.** O vigilante registra a passagem com o motivo. A entrada é decidida pelo Edge Agent; a saída é conciliada pelo movement-service com a permanência aberta.
- **Arquitetura.** Como administrador, a página mostra o estado do disjuntor, da outbox, das réplicas e dos bancos de cada serviço.

### Câmera (opcional)

A camada de percepção lê uma câmera IP, vota entre quadros e publica um evento por veículo. Ela não abre banco e não decide nada.

```bash
pip install -r edge/percepcao/requirements.txt
python edge/percepcao/main.py --fonte http://IP_DA_CAMERA:4747/video
python edge/percepcao/main.py --fonte testdata/Ford_Ka_20150831-20150831_160527.jpg   # sem câmera
```

O reconhecimento é feito por um serviço ANPR externo, acessado por HTTP em `http://127.0.0.1:8010` (opção `--anpr`), que não faz parte deste repositório. Sem ele, use a injeção pelo portal. Opções úteis: `--fps`, `--votos`, `--confirmacoes`, `--carencia`, `--sem-janela`, `--duracao`.

## Verificação

Com o sistema no ar e a carga inicial feita:

```bash
python verificar.py              # 37 verificações da arquitetura
python verificar.py --rapido     # sem derrubar serviços
python verificar_portaria.py     # 28 verificações da guarita e do MySQL
```

`verificar.py` confere, entre outros pontos, que os bancos são separados e sem chave estrangeira entre eles, que a decisão continua com o Authorization Service fora do ar, que eventos repetidos não duplicam efeito e que cada decisão é rastreável pelo `correlacao_id`. Ele lê os arquivos `.db` do disco, por isso vale para a execução local.

### Ferramentas

| Comando | O que faz |
|---|---|
| `python ferramentas/inspecionar.py --tabelas` | Mostra qual tabela vive em qual banco |
| `python ferramentas/inspecionar.py --fk` | Lista todas as chaves estrangeiras |
| `python ferramentas/inspecionar.py --placa ABC1D23` | Rastreia uma placa em todos os bancos |
| `python ferramentas/reconstruir_cadeia.py <correlacao_id>` | Reconstrói a cadeia de uma decisão entre os bancos (`--ultimas 5`, `--completude`) |
| `python ferramentas/injetor_falhas.py --todos` | Experimentos de falha com repetições (requer Docker) |
| `python ferramentas/diagnosticar_rede.py` | Testa conexão e latência com os serviços |

## Estrutura

```
├── central/            identity, vehicle, authorization, audit, sync, movement
├── comum/              regras, eventos e outbox, segurança, utilitários de banco
├── edge/
│   ├── edge_agent/     decisão na borda e disjuntor
│   └── percepcao/      câmera, votação entre quadros, publicação do evento
├── portal/             BFF Flask e interface web
├── ferramentas/        inspeção, injeção de falhas, reconstrução de cadeia
├── testdata/           imagem de teste
├── dados/              bancos SQLite (criados na execução)
├── run_all.py          sobe os oito processos
├── init_dados.py       carga inicial pelas interfaces
├── verificar.py        verificações da arquitetura
├── verificar_portaria.py  verificações da guarita
└── docker-compose.yml  serviços com volumes separados e MySQL exclusivo
```

## Limitações

- Autenticação local por hash de senha; não há integração com diretório institucional (LDAP).
- A integração com o SouIFC real não foi feita: o portal simula a plataforma.
- No modo local, todos os processos rodam na mesma máquina.
- Durante uma indisponibilidade, a réplica da borda pode estar defasada em relação ao centro.
- A placa é dado pessoal quando associável a um titular: a percepção guarda apenas o recorte da placa em `evidencias/`, fora do controle de versão.
