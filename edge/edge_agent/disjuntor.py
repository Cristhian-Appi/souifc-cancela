import threading
import time

FECHADO = "FECHADO"
ABERTO = "ABERTO"
MEIO_ABERTO = "MEIO_ABERTO"


class Disjuntor:
    def __init__(self, limiar_falhas=3, recuperacao_segundos=15.0, nome="authz"):
        self.limiar_falhas = limiar_falhas
        self.recuperacao_segundos = recuperacao_segundos
        self.nome = nome

        self._estado = FECHADO
        self._falhas = 0
        self._aberto_em = 0.0
        self._trava = threading.Lock()

    @property
    def estado(self):
        with self._trava:
            if self._estado == ABERTO:
                if time.time() - self._aberto_em >= self.recuperacao_segundos:
                    self._estado = MEIO_ABERTO
                    print(f"[disjuntor:{self.nome}] período de recuperação vencido → MEIO_ABERTO")
            return self._estado

    def permite_tentativa(self):
        return self.estado in (FECHADO, MEIO_ABERTO)

    def registrar_sucesso(self):
        with self._trava:
            if self._estado != FECHADO:
                print(f"[disjuntor:{self.nome}] chamada bem-sucedida → FECHADO")
            self._estado = FECHADO
            self._falhas = 0

    def registrar_falha(self):
        with self._trava:
            if self._estado == MEIO_ABERTO:
                self._estado = ABERTO
                self._aberto_em = time.time()
                print(f"[disjuntor:{self.nome}] chamada de teste falhou → ABERTO")
                return

            self._falhas += 1
            if self._falhas >= self.limiar_falhas and self._estado == FECHADO:
                self._estado = ABERTO
                self._aberto_em = time.time()
                print(
                    f"[disjuntor:{self.nome}] {self._falhas} falhas consecutivas → ABERTO "
                    f"(próxima tentativa em {self.recuperacao_segundos:.0f}s)"
                )

    def instantaneo(self):
        return {
            "estado": self.estado,
            "falhas": self._falhas,
            "limiar": self.limiar_falhas,
        }
