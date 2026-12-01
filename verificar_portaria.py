import base64
import json
import os
import sys
import time
import uuid
import warnings

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
warnings.filterwarnings("ignore", category=DeprecationWarning)

import httpx
import paho.mqtt.client as mqtt
import pymysql

RAIZ = os.path.dirname(os.path.abspath(__file__))
IDENTITY = os.environ.get("IDENTITY_URL", "http://127.0.0.1:8001")
AUTHZ = os.environ.get("AUTHZ_URL", "http://127.0.0.1:8003")
AUDIT = os.environ.get("AUDIT_URL", "http://127.0.0.1:8004")
MOVEMENT = os.environ.get("MOVEMENT_URL", "http://127.0.0.1:8007")
BROKER = os.environ.get("MQTT_HOST", "127.0.0.1")
BROKER_PORTA = int(os.environ.get("MQTT_PORT", "1883"))
UNIDADE = os.environ.get("UNIDADE", "videira")
FOTO = os.path.join(RAIZ, "testdata", "Ford_Ka_20150831-20150831_160527.jpg")
PLACA_FOTO = "PUX4429"

BANCO = {
    "host": os.environ.get("MOVEMENT_DB_HOST", "127.0.0.1"),
    "port": int(os.environ.get("MOVEMENT_DB_HOST_PORT", "3308")),
    "database": "souifc_movement",
    "user": os.environ.get("MOVEMENT_DB_USER", "movement_svc"),
    "password": os.environ.get("MOVEMENT_DB_PASSWORD", "movement_teste_2026"),
}

resultados = []


def secao(titulo):
    print(f"\n\033[1m{titulo}\033[0m")
    print("─" * 68)


def checar(descricao, condicao, detalhe=""):
    marca = "\033[32mPASSOU\033[0m" if condicao else "\033[31mFALHOU\033[0m"
    print(f"  [{marca}] {descricao}")
    if detalhe:
        print(f"           {detalhe}")
    resultados.append((descricao, bool(condicao)))
    return condicao


def token(matricula):
    resposta = httpx.post(f"{IDENTITY}/identity/sessoes",
                          json={"matricula": matricula, "senha": "123456"}, timeout=5.0)
    return resposta.json().get("access_token") if resposta.status_code == 200 else None


def inserir(faixa, placa, jwt, foto=False, motivo=1):
    corpo = {"placa": placa, "codigo_motivo": motivo}
    if foto:
        with open(FOTO, "rb") as entrada:
            corpo["imagem_base64"] = base64.b64encode(entrada.read()).decode()
        corpo["imagem_tipo"] = "image/jpeg"
    cabecalho = {"Authorization": f"Bearer {jwt}"} if jwt else {}
    return httpx.post(f"{MOVEMENT}/movement/faixas/{faixa}/insercoes-manuais",
                      json=corpo, headers=cabecalho, timeout=70.0)


def dentro(placa):
    lista = httpx.get(f"{MOVEMENT}/movement/movimentacoes",
                      params={"status": "DENTRO", "placa": placa}, timeout=5.0).json()
    return lista[0] if lista else None


class OuvinteCancela:

    def __init__(self):
        self.recebidos = {}
        self.cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1,
                                   client_id=f"verif-portaria-{uuid.uuid4().hex[:6]}")
        self.cliente.on_message = self._receber
        self.cliente.connect(BROKER, BROKER_PORTA, 30)
        self.cliente.subscribe(f"souifc/{UNIDADE}/cancela/#", qos=1)
        self.cliente.loop_start()
        time.sleep(0.5)

    def _receber(self, cliente, userdata, msg):
        try:
            comando = json.loads(msg.payload.decode())
            self.recebidos[comando.get("correlacao_id")] = (msg.topic, comando)
        except ValueError:
            pass

    def esperar(self, correlacao_id, segundos=5):
        limite = time.time() + segundos
        while time.time() < limite:
            if correlacao_id in self.recebidos:
                return self.recebidos[correlacao_id]
            time.sleep(0.1)
        return None

    def encerrar(self):
        self.cliente.loop_stop()
        self.cliente.disconnect()


def testar_processo():
    secao("1. Movement Service no ar")
    try:
        saude = httpx.get(f"{MOVEMENT}/health", timeout=3.0).json()
    except httpx.HTTPError as erro:
        checar("movement-service porta 8007", False, str(erro))
        return False
    checar("movement-service porta 8007", saude.get("status") == "ok",
           f"banco próprio: {saude.get('banco')}")
    checar("Banco MySQL exclusivo acessível", saude.get("banco_ok"),
           "suba com: docker compose up -d mysql" if not saude.get("banco_ok") else "")
    checar("Conectado ao broker MQTT", saude.get("broker"))
    return bool(saude.get("banco_ok"))


def testar_invariantes():
    secao("2. Invariantes arquiteturais no banco MySQL")
    conexao = pymysql.connect(**BANCO, cursorclass=pymysql.cursors.DictCursor)
    with conexao.cursor() as cursor:
        cursor.execute(
            "SELECT TABLE_NAME, REFERENCED_TABLE_SCHEMA, REFERENCED_TABLE_NAME "
            "FROM information_schema.KEY_COLUMN_USAGE "
            "WHERE TABLE_SCHEMA = %s AND REFERENCED_TABLE_NAME IS NOT NULL",
            (BANCO["database"],),
        )
        fks = cursor.fetchall()
        cruzando = [f for f in fks if f["REFERENCED_TABLE_SCHEMA"] != BANCO["database"]]
        checar("Nenhuma chave estrangeira sai do banco do serviço (R2)", not cruzando,
               f"{len(fks)} FK(s) internas: " + ", ".join(
                   f"{f['TABLE_NAME']}→{f['REFERENCED_TABLE_NAME']}" for f in fks))

        cursor.execute("SHOW GRANTS")
        concessoes = [list(l.values())[0].replace("\\_", "_") for l in cursor.fetchall()]
        amplas = [c for c in concessoes if " ON *.* " in c and "USAGE" not in c]
        checar("Credencial do serviço só enxerga o próprio banco (R1)",
               not amplas and any("`souifc_movement`.*" in c for c in concessoes),
               " | ".join(concessoes))

        try:
            cursor.execute("SELECT COUNT(*) FROM mysql.user")
            negado = False
        except pymysql.MySQLError:
            negado = True
        checar("Acesso a outro esquema é recusado pelo próprio MySQL", negado,
               "SELECT em mysql.user com movement_svc → acesso negado")

        cursor.execute(
            "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s",
            (BANCO["database"],),
        )
        tabelas = {l["TABLE_NAME"] for l in cursor.fetchall()}
        alheias = tabelas & {"usuarios", "veiculos", "veiculos_replica", "log_acessos", "audit_log"}
        checar("Nenhuma tabela de outro contexto neste banco", not alheias,
               f"tabelas: {', '.join(sorted(tabelas))}")
    conexao.close()

    citacoes = []
    for pasta in ("central", "edge", "portal"):
        for raiz, _, arquivos in os.walk(os.path.join(RAIZ, pasta)):
            if "movement_service" in raiz:
                continue
            for nome in arquivos:
                if nome.endswith(".py"):
                    with open(os.path.join(raiz, nome), encoding="utf-8") as entrada:
                        fonte = entrada.read()
                    if "souifc_movement" in fonte or "MOVEMENT_DB" in fonte:
                        citacoes.append(nome)
    checar("Nenhum outro serviço conhece as credenciais do banco", not citacoes,
           f"citações: {citacoes}" if citacoes else "só o movement-service as recebe")

    with open(os.path.join(RAIZ, "edge", "edge_agent", "main.py"), encoding="utf-8") as entrada:
        codigo_edge = entrada.read()
    checar("Edge Agent não foi alterado para receber a guarita",
           "faixa" not in codigo_edge and "movement" not in codigo_edge,
           "a inserção manual chega pelo mesmo tópico de percepção")


def testar_faixas_e_seguranca():
    secao("3. Faixas da guarita e controle de acesso")
    faixas = {f["codigo"]: f for f in httpx.get(f"{MOVEMENT}/movement/faixas", timeout=5.0).json()}
    checar("Faixa 'Entrada 01' cadastrada (ENTRADA)",
           faixas.get("entrada-01", {}).get("sentido") == "ENTRADA")
    checar("Faixa 'Saída 01' cadastrada (SAIDA)",
           faixas.get("saida-01", {}).get("sentido") == "SAIDA")

    resposta = inserir("entrada-01", PLACA_FOTO, None)
    checar("Inserção sem credencial é recusada (401)", resposta.status_code == 401)
    resposta = inserir("entrada-01", PLACA_FOTO, token("2021003"))
    checar("Perfil aluno não opera a guarita (403)", resposta.status_code == 403,
           "JWT validado localmente pelo serviço, sem consultar o Identity")
    resposta = inserir("entrada-01", PLACA_FOTO, token("3000001"), motivo=55)
    checar("Motivo fora do catálogo é recusado (400)", resposta.status_code == 400,
           "motivo é sempre código, nunca texto livre")


def testar_fluxo(ouvinte):
    secao("4. Entrada 01 → Saída 01 por inserção manual")
    vigilante = token("3000001")

    if dentro(PLACA_FOTO):
        inserir("saida-01", PLACA_FOTO, vigilante)

    inicio = time.time()
    entrada = inserir("entrada-01", PLACA_FOTO, vigilante, foto=True).json()
    checar("Entrada manual autorizada pelas regras (RN6)",
           entrada.get("status") == "AUTORIZADA",
           f"{entrada.get('status')}: {entrada.get('decisao_motivo')} [{entrada.get('modo')}] "
           f"titular: {entrada.get('titular_nome')} ({(time.time() - inicio) * 1000:.0f} ms com foto)")
    checar("Foto conferida pelo reconhecimento de placas",
           entrada.get("conferencia_foto") == "CONFERE",
           f"conferência: {entrada.get('conferencia_foto')}, placa lida: "
           f"{entrada.get('placa_lida_foto')} (INDISPONIVEL = ANPR fora do ar)")
    comando = ouvinte.esperar(entrada.get("correlacao_id"))
    checar("Comando ABRIR publicado pela borda na cancela de entrada",
           comando and comando[1].get("acao") == "ABRIR"
           and comando[0] == f"souifc/{UNIDADE}/cancela/comando",
           f"tópico: {comando[0] if comando else '-'}")
    aberta = dentro(PLACA_FOTO)
    checar("Permanência aberta (DENTRO) após a entrada", bool(aberta),
           f"movimentação {aberta['uuid'][:8]} desde {aberta['entrada_em']}" if aberta else "")

    saida = inserir("saida-01", PLACA_FOTO, vigilante).json()
    checar("Saída manual conciliada com a entrada",
           saida.get("status") == "SAIDA_REGISTRADA", saida.get("decisao_motivo"))
    comando = ouvinte.esperar(saida.get("correlacao_id"))
    checar("Comando ABRIR publicado na cancela da Saída 01",
           comando and comando[0] == f"souifc/{UNIDADE}/cancela/saida-01/comando",
           f"tópico: {comando[0] if comando else '-'}")
    encerrada = httpx.get(f"{MOVEMENT}/movement/movimentacoes",
                          params={"placa": PLACA_FOTO, "limite": 1}, timeout=5.0).json()
    checar("Permanência ENCERRADA com horário de saída",
           encerrada and encerrada[0]["status"] == "ENCERRADA" and encerrada[0]["saida_em"])
    return entrada, saida


def testar_excecoes():
    secao("5. Exceções e negação")
    vigilante = token("3000001")
    sem_entrada = inserir("saida-01", "YHP7075", vigilante).json()
    if sem_entrada.get("status") == "SAIDA_REGISTRADA":
        sem_entrada = inserir("saida-01", "YHP7075", vigilante).json()
    checar("Saída sem entrada vira exceção (cancela fica fechada)",
           sem_entrada.get("status") == "EXCECAO" and sem_entrada.get("alerta") == "SAIDA_SEM_ENTRADA",
           sem_entrada.get("decisao_motivo"))

    negada = inserir("entrada-01", "ZZZ9999", vigilante).json()
    checar("Placa não cadastrada é negada pela borda (RN1)",
           negada.get("status") == "NEGADA", negada.get("decisao_motivo"))
    checar("Entrada negada não abre permanência", dentro("ZZZ9999") is None)


def testar_rastreabilidade(entrada, saida):
    secao("6. Rastreabilidade entre três bancos (MySQL, authz.db, audit.db)")
    time.sleep(3)
    correlacao = entrada.get("correlacao_id")
    decisoes = httpx.get(f"{AUTHZ}/authz/decisoes/historico",
                         params={"limite": 200}, timeout=5.0).json()
    decisao = next((d for d in decisoes if d.get("correlacao_id") == correlacao), None)
    checar("Decisão da entrada manual no Authorization, mesma correlação",
           decisao is not None, f"confiança registrada: {(decisao or {}).get('confianca')}")
    auditoria = httpx.get(f"{AUDIT}/audit/eventos", params={"correlacao_id": correlacao},
                          timeout=5.0).json()
    tipos = {a["tipo"] for a in auditoria}
    checar("Auditoria recebeu decisão e entrada por eventos",
           {"authz.decisao", "movement.entrada"} <= tipos, f"tipos: {sorted(tipos)}")
    auditoria = httpx.get(f"{AUDIT}/audit/eventos",
                          params={"correlacao_id": saida.get("correlacao_id")}, timeout=5.0).json()
    checar("Auditoria recebeu a saída (outbox do MySQL drenada)",
           any(a["tipo"] == "movement.saida" for a in auditoria))
    outbox = httpx.get(f"{MOVEMENT}/movement/outbox", timeout=5.0).json()
    checar("Outbox do Movement drenada", outbox["pendentes"] == 0,
           f"{outbox['pendentes']} pendente(s), {outbox['publicados']} publicados")


def main():
    print("═" * 68)
    print("  Verificação do contexto de Movimentação (guarita)")
    print("═" * 68)
    if not testar_processo():
        print("\n  Suba o MySQL (docker compose up -d mysql) e rode init_dados.py.")
        return 1
    testar_invariantes()
    testar_faixas_e_seguranca()
    ouvinte = OuvinteCancela()
    try:
        entrada, saida = testar_fluxo(ouvinte)
    finally:
        ouvinte.encerrar()
    testar_excecoes()
    testar_rastreabilidade(entrada, saida)

    total = len(resultados)
    passou = sum(1 for _, ok in resultados if ok)
    print("\n" + "═" * 68)
    print(f"  RESULTADO: {passou}/{total} verificações passaram")
    print("═" * 68)
    falhas = [d for d, ok in resultados if not ok]
    for descricao in falhas:
        print(f"    - {descricao}")
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
