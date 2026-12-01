import json
import os
import platform
import warnings
import sqlite3
import subprocess
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

warnings.filterwarnings("ignore", category=DeprecationWarning)

import httpx
import paho.mqtt.client as mqtt

from comum.banco import caminho

RAIZ = os.path.dirname(os.path.abspath(__file__))
ARQUIVO_PIDS = os.path.join(RAIZ, "dados", "processos.json")
UNIDADE = os.environ.get("UNIDADE", "videira")
BROKER = os.environ.get("MQTT_HOST", "localhost")
TOPICO_PERCEPCAO = f"souifc/{UNIDADE}/percepcao/placa"
TOPICO_CANCELA = f"souifc/{UNIDADE}/cancela/comando"

SERVICOS = {
    "identity-service": 8001,
    "vehicle-service": 8002,
    "authorization-service": 8003,
    "audit-service": 8004,
    "sync-service": 8005,
    "edge-agent": 8006,
}

PROPRIEDADE = {
    "identity.db": {"usuarios", "refresh_tokens"},
    "vehicle.db": {"veiculos", "veiculos_historico", "outbox"},
    "authz.db": {"unidades", "veiculos_replica", "log_acessos", "eventos_processados"},
    "audit.db": {"audit_log", "eventos_processados"},
    "sync.db": {"sync_control", "eventos_processados"},
    "edge_cache.db": {"veiculos_replica", "unidade_replica", "decisoes_pendentes",
                      "eventos_processados"},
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


def informar(texto):
    print(f"           {texto}")


def http_get(url, timeout=3.0):
    try:
        resposta = httpx.get(url, timeout=timeout)
    except httpx.HTTPError:
        return None, None
    try:
        return resposta.status_code, resposta.json()
    except ValueError:
        return resposta.status_code, None


def abrir(nome_banco):
    conexao = sqlite3.connect(caminho(nome_banco))
    conexao.row_factory = sqlite3.Row
    return conexao


def tabelas_de(nome_banco):
    try:
        conexao = abrir(nome_banco)
        linhas = conexao.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        conexao.close()
        return {linha["name"] for linha in linhas}
    except sqlite3.Error:
        return set()


def carregar_pids():
    try:
        with open(ARQUIVO_PIDS, encoding="utf-8") as entrada:
            return json.load(entrada)
    except (OSError, ValueError):
        return {}


def salvar_pid(nome_servico, pid):
    mapa = carregar_pids()
    if nome_servico in mapa:
        mapa[nome_servico]["pid"] = pid
        try:
            with open(ARQUIVO_PIDS, "w", encoding="utf-8") as saida:
                json.dump(mapa, saida, indent=2)
        except OSError:
            pass


def derrubar(nome_servico):
    mapa = carregar_pids()
    if not mapa:
        return None, "dados/processos.json não encontrado: suba com run_all.py"

    info = mapa.get(nome_servico)
    if not info:
        return None, f"{nome_servico} não consta no arquivo de PIDs"

    pid = info["pid"]
    try:
        if platform.system() == "Windows":
            resultado = subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                                       capture_output=True, check=False)
            if resultado.returncode != 0:
                return None, f"PID {pid} já não existe (processo religado fora do run_all)"
        else:
            os.kill(pid, 9)
        time.sleep(2)
        return info, None
    except ProcessLookupError:
        return None, f"PID {pid} já não existe (processo religado fora do run_all)"
    except (OSError, subprocess.SubprocessError) as erro:
        return None, str(erro)


def religar(info):
    ambiente = dict(os.environ)
    ambiente["PYTHONPATH"] = RAIZ
    ambiente["PYTHONUNBUFFERED"] = "1"
    caminho_script = os.path.join(RAIZ, info["script"])
    processo = subprocess.Popen(
        [sys.executable, caminho_script],
        cwd=os.path.dirname(caminho_script),
        env=ambiente,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=(platform.system() != "Windows"),
    )
    salvar_pid(info.get("nome", "authorization-service"), processo.pid)
    for _ in range(25):
        codigo, _ = http_get(f"http://localhost:{info['porta']}/health", timeout=1.0)
        if codigo == 200:
            return True
        time.sleep(1)
    return False


class Guarita:

    def __init__(self):
        self.recebidos = {}
        self.cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1,
                                   client_id=f"verificador-{uuid.uuid4().hex[:6]}")
        self.cliente.on_message = self._ao_receber
        self.cliente.connect(BROKER, 1883, 30)
        self.cliente.subscribe(TOPICO_CANCELA, qos=1)
        self.cliente.loop_start()
        time.sleep(0.5)

    def _ao_receber(self, cliente, userdata, msg):
        try:
            comando = json.loads(msg.payload.decode())
            self.recebidos[comando.get("correlacao_id")] = (comando, time.time())
        except Exception:
            pass

    def passar(self, placa, espera=12.0):
        correlacao = str(uuid.uuid4())
        inicio = time.time()
        self.cliente.publish(
            TOPICO_PERCEPCAO,
            json.dumps({
                "evento_id": str(uuid.uuid4()),
                "correlacao_id": correlacao,
                "placa": placa,
                "confianca": "ALTA",
                "origem": "verificador",
            }),
            qos=1,
        )
        limite = time.time() + espera
        while time.time() < limite:
            if correlacao in self.recebidos:
                comando, recebido_em = self.recebidos[correlacao]
                comando["_latencia_total_ms"] = round((recebido_em - inicio) * 1000, 1)
                return comando
            time.sleep(0.05)
        return None

    def encerrar(self):
        self.cliente.loop_stop()
        self.cliente.disconnect()


def testar_processos():
    secao("1. Processos no ar")
    todos = True
    for nome, porta in SERVICOS.items():
        codigo, corpo = http_get(f"http://localhost:{porta}/health")
        ok = codigo == 200
        todos = todos and ok
        banco = (corpo or {}).get("banco", "")
        checar(f"{nome:24} porta {porta}", ok, f"banco próprio: {banco}" if banco else "")

    codigo, _ = http_get("http://localhost:8080/login")
    checar("portal                   porta 8080", codigo == 200, "não possui banco")
    return todos


def testar_invariantes():
    secao("2. Invariantes arquiteturais (as três regras invioláveis)")

    existentes = [n for n in PROPRIEDADE if os.path.exists(caminho(n))]
    checar(
        "Seis bancos SQLite separados, um por serviço (o MySQL do Movement é conferido em verificar_portaria.py)",
        len(existentes) == 6,
        f"encontrados: {', '.join(existentes)}",
    )

    infraestrutura = {"eventos_processados", "outbox"}
    ocorrencias = {}
    for nome_banco in existentes:
        for tabela in tabelas_de(nome_banco):
            if tabela in infraestrutura:
                continue
            ocorrencias.setdefault(tabela, []).append(nome_banco)

    compartilhadas = {
        tabela: bancos for tabela, bancos in ocorrencias.items() if len(bancos) > 1
    }
    replicas_legitimas = {"veiculos_replica"}
    violacoes = {t: b for t, b in compartilhadas.items() if t not in replicas_legitimas}

    checar(
        "Nenhuma tabela de domínio compartilhada entre serviços",
        not violacoes,
        f"violações: {violacoes}" if violacoes else
        "réplicas independentes (veiculos_replica) não contam como compartilhamento",
    )

    violacoes_fk = []
    for nome_banco in existentes:
        conexao = abrir(nome_banco)
        for tabela in tabelas_de(nome_banco):
            try:
                for fk in conexao.execute(f"PRAGMA foreign_key_list('{tabela}')"):
                    destino = fk["table"]
                    if destino not in PROPRIEDADE.get(nome_banco, set()):
                        violacoes_fk.append(f"{nome_banco}:{tabela} -> {destino}")
            except sqlite3.Error:
                pass
        conexao.close()

    checar(
        "Nenhuma chave estrangeira cruza fronteira de serviço",
        not violacoes_fk,
        f"violações: {violacoes_fk}" if violacoes_fk else
        "FKs existem apenas dentro do mesmo banco",
    )

    try:
        conexao = abrir("vehicle.db")
        linha = conexao.execute(
            "SELECT titular_uuid FROM veiculos LIMIT 1"
        ).fetchone()
        conexao.close()
        valido = bool(linha) and len(str(linha["titular_uuid"])) == 36
        checar(
            "Referência entre contextos é UUID opaco",
            valido,
            f"titular_uuid = {linha['titular_uuid'] if linha else '(sem dados)'}",
        )
    except sqlite3.Error as erro:
        checar("Referência entre contextos é UUID opaco", False, str(erro))

    fonte_edge = os.path.join(RAIZ, "edge", "edge_agent", "main.py")
    try:
        with open(fonte_edge, encoding="utf-8") as entrada:
            codigo_edge = entrada.read()
        centrais = ["identity.db", "vehicle.db", "authz.db", "audit.db", "sync.db"]
        citados = [b for b in centrais if b in codigo_edge]
        checar(
            "Edge Agent não referencia nenhum banco central",
            not citados,
            f"referências encontradas: {citados}" if citados else
            "usa apenas edge_cache.db",
        )
    except OSError as erro:
        checar("Edge Agent não referencia nenhum banco central", False, str(erro))

    try:
        with open(os.path.join(RAIZ, "portal", "main.py"), encoding="utf-8") as entrada:
            codigo_portal = entrada.read()
        with open(os.path.join(RAIZ, "portal", "clientes.py"), encoding="utf-8") as entrada:
            codigo_portal += entrada.read()
        checar(
            "Portal não acessa banco de dados (é BFF)",
            "sqlite3" not in codigo_portal and ".db" not in codigo_portal,
            "toda leitura passa pelas interfaces dos serviços",
        )
    except OSError as erro:
        checar("Portal não acessa banco de dados (é BFF)", False, str(erro))


def testar_replicacao():
    secao("3. Replicação por eventos")

    conexao = abrir("vehicle.db")
    origem = conexao.execute("SELECT COUNT(*) AS n FROM veiculos WHERE ativo = 1").fetchone()["n"]
    conexao.close()

    totais = {}
    for nome, arquivo in (("Authorization", "authz.db"), ("Edge Agent", "edge_cache.db")):
        conexao = abrir(arquivo)
        totais[nome] = conexao.execute(
            "SELECT COUNT(*) AS n FROM veiculos_replica WHERE ativo = 1"
        ).fetchone()["n"]
        conexao.close()

    checar(
        "Veículos propagaram para a réplica do Authorization",
        totais["Authorization"] == origem and origem > 0,
        f"origem: {origem} | réplica: {totais['Authorization']}",
    )
    checar(
        "Veículos propagaram para a réplica da borda",
        totais["Edge Agent"] == origem and origem > 0,
        f"origem: {origem} | réplica: {totais['Edge Agent']}",
    )

    conexao = abrir("vehicle.db")
    pendentes = conexao.execute(
        "SELECT COUNT(*) AS n FROM outbox WHERE publicado_em IS NULL"
    ).fetchone()["n"]
    conexao.close()
    checar("Outbox drenada (nenhum evento preso)", pendentes == 0,
           f"{pendentes} evento(s) pendente(s)")


def testar_regras():
    secao("4. Regras de negócio (RN1 a RN6)")

    def decidir(placa):
        codigo, corpo = http_get(
            f"http://localhost:8003/authz/decisoes?placa={placa}&unidade={UNIDADE}"
        )
        return corpo or {}

    d = decidir("YEM6256")
    checar("RN6 veículo regular é autorizado", d.get("autorizado") is True,
           f"{d.get('motivo')}: titular: {d.get('titular')}")

    d = decidir("ZZZ9999")
    checar("RN1 placa não cadastrada é negada",
           d.get("autorizado") is False and "não cadastrada" in d.get("motivo", ""),
           d.get("motivo"))

    httpx.post(
        "http://localhost:8002/vehicle/veiculos",
        json={"placa": "OUT1234", "titular_uuid": _um_titular(),
              "modelo": "Teste", "cor": "Teste", "unidade_codigo": "camboriu"},
        timeout=5.0,
    )
    time.sleep(2.5)
    d = decidir("OUT1234")
    checar("RN4 veículo de outra unidade é negado",
           d.get("autorizado") is False and "unidade" in d.get("motivo", "").lower(),
           d.get("motivo"))

    httpx.post(
        "http://localhost:8002/vehicle/veiculos/DEF5678/suspensao",
        json={"suspenso_ate": "2027-12-31T23:59:00"}, timeout=5.0,
    )
    time.sleep(2.5)
    d = decidir("DEF5678")
    checar("RN2 veículo suspenso é negado",
           d.get("autorizado") is False and "suspens" in d.get("motivo", "").lower(),
           d.get("motivo"))

    httpx.post("http://localhost:8002/vehicle/veiculos/DEF5678/reativacao",
               json={}, timeout=5.0)
    time.sleep(2)

    httpx.post(
        "http://localhost:8002/vehicle/veiculos",
        json={"placa": "EXP1234", "titular_uuid": _um_titular(),
              "modelo": "Teste", "cor": "Teste", "unidade_codigo": UNIDADE,
              "valido_ate": "2020-01-01T00:00:00"},
        timeout=5.0,
    )
    time.sleep(2.5)
    d = decidir("EXP1234")
    checar("RN3 acesso expirado é negado",
           d.get("autorizado") is False and "expirado" in d.get("motivo", "").lower(),
           d.get("motivo"))

    httpx.patch(f"http://localhost:8003/authz/unidades/{UNIDADE}",
                json={"horario_abertura": "03:00", "horario_fechamento": "03:01",
                      "restricao_horario": True}, timeout=5.0)
    time.sleep(1)
    d = decidir("YEM6256")
    checar("RN5 fora do horário é negado",
           d.get("autorizado") is False and "horário" in d.get("motivo", "").lower(),
           d.get("motivo"))

    httpx.patch(f"http://localhost:8003/authz/unidades/{UNIDADE}",
                json={"horario_abertura": "06:00", "horario_fechamento": "22:00",
                      "restricao_horario": False}, timeout=5.0)
    time.sleep(1)


def _um_titular():
    codigo, corpo = http_get("http://localhost:8001/identity/usuarios")
    return corpo[0]["uuid"] if corpo else None


def testar_fluxo(guarita):
    secao("5. Fluxo ponta a ponta (percepção → borda → cancela)")

    comando = guarita.passar("YEM6256")
    checar("Evento de placa produz comando da cancela", comando is not None,
           "o Edge Agent está no ar?" if not comando else "")
    if not comando:
        return

    checar("Decisão correta e em modo ONLINE",
           comando.get("decisao") == "conceder" and comando.get("modo") == "ONLINE",
           f"{comando.get('acao')}: {comando.get('motivo')} "
           f"[{comando.get('modo')}] {comando.get('_latencia_total_ms')} ms")
    checar("Titular resolvido na decisão", bool(comando.get("titular")),
           f"titular: {comando.get('titular')} ({comando.get('cargo')})")
    checar("Comando carrega identificador de correlação",
           bool(comando.get("correlacao_id")))


def testar_resiliencia(guarita):
    secao("6. Resiliência (F1: Authorization Service indisponível)")

    info, motivo = derrubar("authorization-service")
    if not info:
        checar("Encerrar o Authorization Service", False, motivo)
        return
    info["nome"] = "authorization-service"

    codigo, _ = http_get("http://localhost:8003/health", timeout=2.0)
    checar("Authorization Service fora do ar", codigo is None)

    decisao = []
    total = []
    modos = []
    for i in range(5):
        comando = guarita.passar("ABC1234")
        if comando:
            decisao.append(comando.get("latencia_ms", 0))
            total.append(comando["_latencia_total_ms"])
            modos.append(comando.get("modo"))
            informar(f"passagem {i + 1}: {comando.get('modo'):8} "
                     f"decisão {comando.get('latencia_ms'):7} ms | "
                     f"ponta a ponta {comando['_latencia_total_ms']:7} ms")
        time.sleep(0.4)

    checar("Cancela continua decidindo sem o serviço central",
           len(decisao) == 5, f"{len(decisao)}/5 decisões produzidas")
    checar("Todas as decisões em modo OFFLINE",
           all(m == "OFFLINE" for m in modos), f"modos: {set(modos)}")

    if len(decisao) >= 4:
        antes = max(decisao[:3])
        depois = min(decisao[3:])
        queda = antes / max(depois, 0.01)
        checar(
            "Disjuntor abriu (latência da decisão despenca)",
            queda >= 2.0,
            f"tentativas com disjuntor fechado: até {antes} ms → "
            f"com disjuntor aberto: {depois} ms (queda de {queda:.0f}x)",
        )
        informar(f"ponta a ponta: {min(total)}–{max(total)} ms "
                 f"(inclui ~40 ms de trajeto MQTT, que o disjuntor não afeta)")

    codigo, estado = http_get("http://localhost:8006/edge/estado")
    if estado:
        checar("Disjuntor em estado ABERTO",
               estado["disjuntor"]["estado"] == "ABERTO",
               f"estado: {estado['disjuntor']['estado']}, "
               f"pendentes: {estado['decisoes_pendentes']}")

    secao("7. Recuperação (religar e drenar as pendências)")
    ok = religar(info)
    checar("Authorization Service religado", ok)

    if ok:
        informar("aguardando o período de recuperação do disjuntor (até 25 s)...")
        drenou = False
        for _ in range(25):
            time.sleep(1)
            codigo, estado = http_get("http://localhost:8006/edge/estado")
            if estado and estado["decisoes_pendentes"] == 0:
                drenou = True
                break
        checar("Decisões off-line drenaram para o histórico central", drenou,
               f"pendentes: {(estado or {}).get('decisoes_pendentes', '?')}")

        codigo, historico = http_get(
            "http://localhost:8003/authz/decisoes/historico?limite=20"
        )
        offline = [l for l in (historico or []) if l.get("modo") == "OFFLINE"]
        checar("Decisões OFFLINE constam no histórico central",
               len(offline) > 0, f"{len(offline)} registro(s) em modo OFFLINE")


def testar_idempotencia():
    secao("8. Idempotência (F5: evento duplicado)")

    conexao = abrir("vehicle.db")
    linha = conexao.execute(
        "SELECT topico, carga FROM outbox ORDER BY criado_em DESC LIMIT 1"
    ).fetchone()
    conexao.close()

    if not linha:
        checar("Há evento na outbox para reenviar", False)
        return

    def instantaneo():
        conexao = abrir("edge_cache.db")
        processados = conexao.execute(
            "SELECT COUNT(*) AS n FROM eventos_processados"
        ).fetchone()["n"]
        estado = conexao.execute(
            "SELECT placa, status, versao FROM veiculos_replica ORDER BY placa"
        ).fetchall()
        conexao.close()
        return processados, [tuple(l) for l in estado]

    antes_n, antes_estado = instantaneo()

    cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, client_id="verif-idem")
    cliente.connect(BROKER, 1883, 30)
    cliente.loop_start()
    for _ in range(3):
        cliente.publish(linha["topico"], linha["carga"], qos=1)
        time.sleep(0.5)
    time.sleep(2.5)
    cliente.loop_stop()
    cliente.disconnect()

    depois_n, depois_estado = instantaneo()

    checar("Evento duplicado não é reprocessado", antes_n == depois_n,
           f"eventos processados: {antes_n} → {depois_n}")
    checar("Estado da réplica permanece inalterado", antes_estado == depois_estado,
           "nenhuma divergência após 3 reenvios do mesmo evento_id")


def testar_rastreabilidade():
    secao("9. Rastreabilidade entre bancos separados")

    conexao = abrir("authz.db")
    decisoes = conexao.execute(
        "SELECT correlacao_id FROM log_acessos WHERE correlacao_id IS NOT NULL"
    ).fetchall()
    conexao.close()

    if not decisoes:
        checar("Há decisões registradas", False)
        return

    completas = 0
    for linha in decisoes:
        correlacao = linha["correlacao_id"]
        conexao = abrir("audit.db")
        tem_auditoria = conexao.execute(
            "SELECT 1 FROM audit_log WHERE correlacao_id = ? LIMIT 1", (correlacao,)
        ).fetchone()
        conexao.close()
        if tem_auditoria:
            completas += 1

    proporcao = completas / len(decisoes)
    checar("Cadeia reconstruível por correlacao_id entre bancos distintos",
           proporcao >= 0.95,
           f"{completas}/{len(decisoes)} decisões com cadeia completa ({proporcao:.1%})")


def relatorio():
    total = len(resultados)
    passou = sum(1 for _, ok in resultados if ok)
    falhou = [descricao for descricao, ok in resultados if not ok]

    print("\n" + "═" * 68)
    print(f"  RESULTADO: {passou}/{total} verificações passaram")
    print("═" * 68)

    if falhou:
        print("\n  Falhas:")
        for descricao in falhou:
            print(f"    - {descricao}")
        print("\n  O sistema NÃO está 100%. Veja os detalhes acima.")
        return 1

    print("\n  \033[32mTudo passou.\033[0m A arquitetura está íntegra:")
    print("    seis bancos SQLite separados, sem tabela de domínio compartilhada,")
    print("    sem chave estrangeira cruzando serviço, borda autônoma,")
    print("    replicação por eventos, idempotência e rastreabilidade.")
    print("    (o MySQL do Movement é conferido em verificar_portaria.py)")
    return 0


def main():
    rapido = "--rapido" in sys.argv

    print("═" * 68)
    print("  Verificação da Plataforma SouIFC")
    print("═" * 68)

    if not testar_processos():
        print("\n  Nem todos os serviços responderam.")
        print("  Suba com:  python run_all.py     e rode:  python init_dados.py")
        return 1

    testar_invariantes()
    testar_replicacao()
    testar_regras()

    guarita = Guarita()
    try:
        testar_fluxo(guarita)
        if not rapido:
            testar_resiliencia(guarita)
    finally:
        guarita.encerrar()

    testar_idempotencia()
    testar_rastreabilidade()
    return relatorio()


if __name__ == "__main__":
    sys.exit(main())
