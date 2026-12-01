import time
from collections import Counter


def diferenca(a, b):
    if len(a) != len(b):
        return max(len(a), len(b))
    return sum(1 for x, y in zip(a, b) if x != y)


class JanelaVotacao:
    def __init__(self, votos_minimos=3, maioria_minima=0.6,
                 carencia_segundos=20.0, ocioso_para_fechar=2.0, confirmacoes=2):
        self.votos_minimos = votos_minimos
        self.maioria_minima = maioria_minima
        self.carencia_segundos = carencia_segundos
        self.ocioso_para_fechar = ocioso_para_fechar
        self.confirmacoes = max(1, confirmacoes)

        self._votos = Counter()
        self._confiancas = {}
        self._ultimo_veiculo = 0.0
        self._candidata = None
        self._rodadas = 0
        self._vistas = {}

    def registrar_ausencia(self):
        if (self._votos or self._candidata) and \
                (time.time() - self._ultimo_veiculo) > self.ocioso_para_fechar:
            self._zerar_rodada()
            self._candidata, self._rodadas = None, 0

    def registrar_presenca(self):
        self._ultimo_veiculo = time.time()

    def votar(self, placa, confianca):
        agora = time.time()
        self._ultimo_veiculo = agora

        presente = self._publicada_proxima(placa)
        if presente:
            self._vistas[presente] = agora
            self._zerar_rodada()
            self._candidata, self._rodadas = None, 0
            return None

        peso = 2 if confianca == "ALTA" else 1
        self._votos[placa] += peso

        if confianca == "ALTA" or placa not in self._confiancas:
            self._confiancas[placa] = confianca

        total = sum(self._votos.values())
        if total < self.votos_minimos:
            return None

        vencedora, votos = self._votos.most_common(1)[0]
        if votos / total < self.maioria_minima:
            return None

        confianca_vencedora = self._confiancas.get(vencedora, "MEDIA")
        self._zerar_rodada()
        if vencedora == self._candidata:
            self._rodadas += 1
        else:
            self._candidata, self._rodadas = vencedora, 1
        if self._rodadas < self.confirmacoes:
            return None

        self._candidata, self._rodadas = None, 0
        self._vistas[vencedora] = agora
        return {
            "placa": vencedora,
            "confianca": confianca_vencedora,
            "votos": votos,
            "total_votos": total,
            "confirmacoes": self.confirmacoes,
        }

    def _zerar_rodada(self):
        self._votos.clear()
        self._confiancas.clear()

    def _publicada_proxima(self, placa):
        agora = time.time()
        for publicada, vista in list(self._vistas.items()):
            if agora - vista >= self.carencia_segundos:
                del self._vistas[publicada]
        if placa in self._vistas:
            return placa
        for publicada in self._vistas:
            if diferenca(placa, publicada) <= 1:
                return publicada
        return None

    def estado(self):
        agora = time.time()
        recentes = [(p, v) for p, v in self._vistas.items() if agora - v < 1.5]
        if recentes:
            placa, _ = max(recentes, key=lambda x: x[1])
            return f"{placa} já publicada: aguardando o veículo sair"
        if self._candidata:
            return f"confirmando: {self._candidata} ({self._rodadas}/{self.confirmacoes})"
        if not self._votos:
            return "aguardando"
        total = sum(self._votos.values())
        vencedora, votos = self._votos.most_common(1)[0]
        return f"votando: {vencedora} ({votos}/{total})"
