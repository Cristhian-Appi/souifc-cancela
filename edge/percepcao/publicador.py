import json
import time

from comum import eventos


class Publicador:
    def __init__(self, faixa, origem="camera_ip", fonte=""):
        self.faixa = faixa
        self.origem = origem
        self.fonte = fonte
        self.cliente = eventos.ClienteMQTT("percepcao")
        self.cliente._cliente.will_set(
            eventos.TOPICO_PERCEPCAO_ESTADO,
            json.dumps({"online": False, "faixa": faixa}),
            qos=1, retain=True,
        )

    def iniciar(self, espera=10.0):
        self.cliente.iniciar()
        limite = time.time() + espera
        while not self.cliente.conectado and time.time() < limite:
            time.sleep(0.1)
        if self.cliente.conectado:
            self._estado(True)
        return self.cliente.conectado

    def _estado(self, online):
        self.cliente.publicar(eventos.TOPICO_PERCEPCAO_ESTADO, {
            "online": online, "faixa": self.faixa, "origem": self.origem,
            "ocorrido_em": eventos.agora_iso(),
        }, reter=True)

    def publicar(self, placa, confianca, evidencia=None):
        evento = {
            "evento_id": eventos.novo_id(),
            "correlacao_id": eventos.novo_id(),
            "ocorrido_em": eventos.agora_iso(),
            "unidade": eventos.UNIDADE,
            "placa": placa,
            "confianca": confianca,
            "origem": self.origem,
            "faixa": self.faixa,
            "evidencia": evidencia,
        }
        enviado = self.cliente.publicar(eventos.TOPICO_PERCEPCAO, evento, reter=False)
        return evento if enviado else None

    def encerrar(self):
        if self.cliente.conectado:
            self._estado(False)
            time.sleep(0.3)
        self.cliente.encerrar()
