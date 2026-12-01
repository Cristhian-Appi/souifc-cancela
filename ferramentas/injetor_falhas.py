import argparse
import csv
import json
import os
import signal
import statistics
import subprocess
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx
import paho.mqtt.client as mqtt

from comum.banco import caminho

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BROKER = os.environ.get("MQTT_HOST", "localhost")
UNIDADE = os.environ.get("UNIDADE", "videira")
TOPICO_PERCEPCAO = f"souifc/{UNIDADE}/percepcao/placa"
TOPICO_CANCELA = f"souifc/{UNIDADE}/cancela/comando"

PLACAS_TESTE = ["ABC1234", "DEF5678", "YEM6256", "ZZZ9999", "TMP9999"]
SAIDA = os.path.join(RAIZ, "resultados")


class Coletor:

    def __init__(self):
        self.respostas = {}
        self.cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1,
                                   client_id=f"injetor-{uuid.uuid4().hex[:6]}")
        self.cliente.on_message = self._ao_receber
        self.cliente.connect(BROKER, 1883, 30)
        self.cliente.subscribe(TOPICO_CANCELA, qos=1)
        self.cliente.loop_start()

    def _ao_receber(self, cliente, userdata, msg):
        try:
            comando = json.loads(msg.payload.decode())
            correlacao = comando.get("correlacao_id")
            if correlacao in self.respostas:
                self.respostas[correlacao]["recebido_em"] = time.time()
                self.respostas[correlacao]["comando"] = comando
        except Exception:
            pass

    def medir(self, placa, espera=12.0):
        correlacao = str(uuid.uuid4())
        self.respostas[correlacao] = {"enviado_em": time.time()}
        self.cliente.publish(
            TOPICO_PERCEPCAO,
            json.dumps({
                "evento_id": str(uuid.uuid4()),
                "correlacao_id": correlacao,
                "placa": placa,
                "confianca": "ALTA",
                "origem": "injetor",
            }),
            qos=1,
        )

        limite = time.time() + espera
        while time.time() < limite:
            registro = self.respostas[correlacao]
            if "recebido_em" in registro:
                return {
                    "correlacao_id": correlacao,
                    "placa": placa,
                    "latencia_ms": round(
                        (registro["recebido_em"] - registro["enviado_em"]) * 1000, 1
                    ),
                    "modo": registro["comando"].get("modo"),
                    "decisao": registro["comando"].get("decisao"),
                    "motivo": registro["comando"].get("motivo"),
                }
            time.sleep(0.05)
        return {"correlacao_id": correlacao, "placa": placa, "latencia_ms": None,
                "modo": None, "decisao": None, "motivo": "sem resposta"}

    def encerrar(self):
        self.cliente.loop_stop()
        self.cliente.disconnect()


def pid_do_servico(fragmento):
    try:
        saida = subprocess.check_output(["pgrep", "-f", fragmento], text=True)
        return int(saida.strip().split("\n")[0])
    except (subprocess.CalledProcessError, ValueError):
        return None


def derrubar(fragmento):
    pid = pid_do_servico(fragmento)
    if pid:
        os.kill(pid, signal.SIGKILL)
        time.sleep(2)
    return pid


def religar(script, porta):
    caminho_script = os.path.join(RAIZ, script)
    ambiente = dict(os.environ)
    ambiente["PYTHONPATH"] = RAIZ
    subprocess.Popen(
        [sys.executable, caminho_script],
        cwd=os.path.dirname(caminho_script),
        env=ambiente,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    for _ in range(20):
        try:
            if httpx.get(f"http://localhost:{porta}/health", timeout=1).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(1)
    return False


def executar(nome, repeticoes, preparar=None, restaurar=None):
    print(f"\n{'═' * 64}\n  {nome}: {repeticoes} repetições\n{'═' * 64}")

    if preparar:
        preparar()

    coletor = Coletor()
    medidas = []
    try:
        for i in range(repeticoes):
            placa = PLACAS_TESTE[i % len(PLACAS_TESTE)]
            medida = coletor.medir(placa)
            medida["cenario"] = nome
            medida["repeticao"] = i + 1
            medidas.append(medida)
            if (i + 1) % 10 == 0:
                print(f"  {i + 1}/{repeticoes}...")
            time.sleep(0.3)
    finally:
        coletor.encerrar()
        if restaurar:
            restaurar()

    resumir(nome, medidas)
    gravar(nome, medidas)
    return medidas


def resumir(nome, medidas):
    validas = [m["latencia_ms"] for m in medidas if m["latencia_ms"] is not None]
    modos = {}
    for medida in medidas:
        modos[medida["modo"]] = modos.get(medida["modo"], 0) + 1

    print(f"\n  Decisões produzidas      {len(validas)}/{len(medidas)}")
    if validas:
        ordenadas = sorted(validas)
        p95 = ordenadas[min(int(len(ordenadas) * 0.95), len(ordenadas) - 1)]
        print(f"  Latência mediana         {statistics.median(validas):.1f} ms")
        print(f"  Percentil 95             {p95:.1f} ms")
    print(f"  Modos                    {modos}")


def gravar(nome, medidas):
    os.makedirs(SAIDA, exist_ok=True)
    arquivo = os.path.join(SAIDA, f"{nome.lower().replace(' ', '_')}.csv")
    with open(arquivo, "w", newline="", encoding="utf-8") as saida:
        escritor = csv.DictWriter(
            saida,
            fieldnames=["cenario", "repeticao", "placa", "latencia_ms", "modo",
                        "decisao", "motivo", "correlacao_id"],
        )
        escritor.writeheader()
        escritor.writerows(medidas)
    print(f"  Gravado em               {arquivo}")


def linha_base(n):
    return executar("Linha de base", n)


def f1(n):
    return executar(
        "F1 Authorization indisponivel", n,
        preparar=lambda: (print("  [injetando] encerrando authorization-service"),
                          derrubar("authorization_service/main.py")),
        restaurar=lambda: (print("  [restaurando] religando authorization-service"),
                           religar("central/authorization_service/main.py", 8003)),
    )


def f3(n):
    def preparar():
        print("  [injetando] encerrando broker MQTT")
        derrubar("mosquitto")

    def restaurar():
        print("  [restaurando] religando broker")
        subprocess.Popen(["mosquitto", "-c", os.path.join(RAIZ, "mosquitto.conf"), "-d"])
        time.sleep(5)

    return executar("F3 Broker indisponivel", n, preparar, restaurar)


def f5(n):
    print(f"\n{'═' * 64}\n  F5 Evento duplicado\n{'═' * 64}")

    import sqlite3

    def estado_replica():
        conexao = sqlite3.connect(caminho("edge_cache.db"))
        conexao.row_factory = sqlite3.Row
        linhas = conexao.execute(
            "SELECT placa, status, versao FROM veiculos_replica ORDER BY placa"
        ).fetchall()
        processados = conexao.execute(
            "SELECT COUNT(*) AS n FROM eventos_processados"
        ).fetchone()["n"]
        conexao.close()
        return [dict(linha) for linha in linhas], processados

    conexao = sqlite3.connect(caminho("vehicle.db"))
    conexao.row_factory = sqlite3.Row
    linha = conexao.execute(
        "SELECT topico, carga FROM outbox ORDER BY criado_em DESC LIMIT 1"
    ).fetchone()
    conexao.close()

    if not linha:
        print("  Nenhum evento na outbox para reenviar. Cadastre um veículo antes.")
        return []

    antes, processados_antes = estado_replica()
    cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, client_id="injetor-f5")
    cliente.connect(BROKER, 1883, 30)
    cliente.loop_start()

    for i in range(n):
        cliente.publish(linha["topico"], linha["carga"], qos=1)
        time.sleep(0.4)

    time.sleep(3)
    cliente.loop_stop()
    cliente.disconnect()

    depois, processados_depois = estado_replica()
    divergencias = sum(1 for a, d in zip(antes, depois) if a != d)

    print(f"\n  Reenvios do mesmo evento_id      {n}")
    print(f"  Eventos processados antes        {processados_antes}")
    print(f"  Eventos processados depois       {processados_depois}")
    print(f"  Divergência de estado            {divergencias}")
    print("  " + ("IDEMPOTÊNCIA CONFIRMADA" if divergencias == 0 else "FALHA: estado mudou"))
    return []


def main():
    analisador = argparse.ArgumentParser(description="Injetor de falhas da plataforma SouIFC")
    analisador.add_argument("--cenario", choices=["F1", "F3", "F5"])
    analisador.add_argument("--linha-base", action="store_true")
    analisador.add_argument("--todos", action="store_true")
    analisador.add_argument("--repeticoes", type=int, default=30)
    args = analisador.parse_args()

    if args.todos:
        linha_base(args.repeticoes)
        f1(args.repeticoes)
        time.sleep(18)
        f5(3)
    elif args.linha_base:
        linha_base(args.repeticoes)
    elif args.cenario == "F1":
        f1(args.repeticoes)
    elif args.cenario == "F3":
        f3(args.repeticoes)
    elif args.cenario == "F5":
        f5(args.repeticoes if args.repeticoes <= 5 else 3)
    else:
        analisador.print_help()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
