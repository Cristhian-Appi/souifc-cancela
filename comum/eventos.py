import json
import os
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone

import paho.mqtt.client as mqtt

BROKER_HOST = os.environ.get("MQTT_HOST", "localhost")
BROKER_PORTA = int(os.environ.get("MQTT_PORT", "1883"))
UNIDADE = os.environ.get("UNIDADE", "videira")

TOPICO_PERCEPCAO = f"souifc/{UNIDADE}/percepcao/placa"
TOPICO_PERCEPCAO_ESTADO = f"souifc/{UNIDADE}/percepcao/estado"
TOPICO_CANCELA = f"souifc/{UNIDADE}/cancela/comando"
TOPICO_VEICULO_CADASTRADO = "souifc/eventos/vehicle/cadastrado"
TOPICO_VEICULO_ALTERADO = "souifc/eventos/vehicle/alterado"
TOPICO_VEICULO_SUSPENSO = "souifc/eventos/vehicle/suspenso"
TOPICO_VEICULO_REMOVIDO = "souifc/eventos/vehicle/removido"
TOPICO_DECISAO = "souifc/eventos/authz/decisao"
TOPICO_POLITICA = "souifc/eventos/authz/politica"
TOPICO_AUDITORIA = "souifc/eventos/audit/registro"
TOPICO_MOVIMENTO_ENTRADA = "souifc/eventos/movement/entrada"
TOPICO_MOVIMENTO_SAIDA = "souifc/eventos/movement/saida"
TOPICO_MOVIMENTO_EXCECAO = "souifc/eventos/movement/excecao"


def topico_cancela_faixa(faixa_codigo):
    return f"souifc/{UNIDADE}/cancela/{faixa_codigo}/comando"


def agora_iso():
    return datetime.now(timezone.utc).isoformat()


def novo_id():
    return str(uuid.uuid4())


def montar_evento(tipo, dados, versao=None, correlacao_id=None):
    evento = {
        "evento_id": novo_id(),
        "tipo": tipo,
        "ocorrido_em": agora_iso(),
        "correlacao_id": correlacao_id or novo_id(),
        "dados": dados,
    }
    if versao is not None:
        evento["versao"] = versao
    return evento


class ClienteMQTT:

    def __init__(self, nome):
        self.nome = nome
        self.conectado = False
        self._cliente = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION1,
            client_id=f"{nome}-{uuid.uuid4().hex[:6]}",
        )
        self._cliente.on_connect = self._ao_conectar
        self._cliente.on_disconnect = self._ao_desconectar
        self._assinaturas = {}

    def _ao_conectar(self, cliente, userdata, flags, rc):
        self.conectado = rc == 0
        if self.conectado:
            for topico in self._assinaturas:
                cliente.subscribe(topico, qos=1)
            print(f"[{self.nome}] conectado ao broker ({len(self._assinaturas)} tópicos)")

    def _ao_desconectar(self, cliente, userdata, rc):
        self.conectado = False
        print(f"[{self.nome}] desconectado do broker (rc={rc})")

    def iniciar(self):
        def tentar():
            while True:
                try:
                    self._cliente.connect(BROKER_HOST, BROKER_PORTA, keepalive=30)
                    self._cliente.loop_start()
                    return
                except Exception as erro:
                    print(f"[{self.nome}] broker indisponível ({erro}); nova tentativa em 3s")
                    time.sleep(3)

        threading.Thread(target=tentar, daemon=True).start()
        return self

    def assinar(self, topico, callback):
        self._assinaturas[topico] = callback

        def ao_receber(cliente, userdata, msg):
            try:
                callback(json.loads(msg.payload.decode()))
            except Exception as erro:
                print(f"[{self.nome}] erro ao processar {msg.topic}: {erro}")

        self._cliente.message_callback_add(topico, ao_receber)
        if self.conectado:
            self._cliente.subscribe(topico, qos=1)

    def publicar(self, topico, evento, reter=False):
        resultado = self._cliente.publish(topico, json.dumps(evento), qos=1, retain=reter)
        return resultado.rc == mqtt.MQTT_ERR_SUCCESS

    def encerrar(self):
        self._cliente.loop_stop()
        try:
            self._cliente.disconnect()
        except Exception:
            pass


SQL_OUTBOX = """
CREATE TABLE IF NOT EXISTS outbox (
    evento_id    TEXT PRIMARY KEY,
    topico       TEXT NOT NULL,
    carga        TEXT NOT NULL,
    criado_em    TEXT NOT NULL,
    publicado_em TEXT
)
"""


def gravar_na_outbox(conexao, topico, evento):
    conexao.execute(
        "INSERT INTO outbox (evento_id, topico, carga, criado_em) VALUES (?, ?, ?, ?)",
        (evento["evento_id"], topico, json.dumps(evento), agora_iso()),
    )


def publicar_da_outbox(caminho_banco, cliente, intervalo=1.0):

    def laco():
        while True:
            time.sleep(intervalo)
            if not cliente.conectado:
                continue
            try:
                conexao = sqlite3.connect(caminho_banco)
                conexao.row_factory = sqlite3.Row
                pendentes = conexao.execute(
                    "SELECT evento_id, topico, carga FROM outbox "
                    "WHERE publicado_em IS NULL ORDER BY criado_em LIMIT 50"
                ).fetchall()

                for linha in pendentes:
                    if cliente.publicar(linha["topico"], json.loads(linha["carga"])):
                        conexao.execute(
                            "UPDATE outbox SET publicado_em = ? WHERE evento_id = ?",
                            (agora_iso(), linha["evento_id"]),
                        )
                conexao.commit()
                conexao.close()
            except Exception as erro:
                print(f"[outbox] falha ao drenar: {erro}")

    threading.Thread(target=laco, daemon=True).start()


SQL_EVENTOS_PROCESSADOS = """
CREATE TABLE IF NOT EXISTS eventos_processados (
    evento_id    TEXT PRIMARY KEY,
    processado_em TEXT NOT NULL
)
"""


class ConsumidorIdempotente:

    def __init__(self, caminho_banco):
        self.caminho_banco = caminho_banco

    def ja_processado(self, conexao, evento_id):
        linha = conexao.execute(
            "SELECT 1 FROM eventos_processados WHERE evento_id = ?", (evento_id,)
        ).fetchone()
        return linha is not None

    def marcar(self, conexao, evento_id):
        conexao.execute(
            "INSERT OR IGNORE INTO eventos_processados (evento_id, processado_em) VALUES (?, ?)",
            (evento_id, agora_iso()),
        )

    def processar(self, evento, aplicar, versao_atual=None):
        conexao = sqlite3.connect(self.caminho_banco)
        conexao.row_factory = sqlite3.Row
        try:
            if self.ja_processado(conexao, evento["evento_id"]):
                return False

            if versao_atual and "versao" in evento:
                atual = versao_atual(conexao, evento)
                if atual is not None and evento["versao"] <= atual:
                    self.marcar(conexao, evento["evento_id"])
                    conexao.commit()
                    return False

            aplicar(conexao, evento)
            self.marcar(conexao, evento["evento_id"])
            conexao.commit()
            return True
        finally:
            conexao.close()
