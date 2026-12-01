import threading
import time

import cv2


class CameraIP:
    def __init__(self, url, nome="guarita", timeout_leitura=5.0):
        self.url = url
        self.nome = nome
        self.timeout_leitura = timeout_leitura

        self._captura = None
        self._quadro = None
        self._instante_quadro = 0.0
        self._lock = threading.Lock()
        self._rodando = False
        self._thread = None
        self.conectada = False

    def iniciar(self):
        self._rodando = True
        self._thread = threading.Thread(target=self._laco, daemon=True)
        self._thread.start()
        return self

    def parar(self):
        self._rodando = False
        if self._thread:
            self._thread.join(timeout=2.0)
        if self._captura:
            self._captura.release()

    def ler(self):
        with self._lock:
            if self._quadro is None:
                return None, None
            return self._quadro.copy(), time.time() - self._instante_quadro

    def _abrir(self):
        captura = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
        if not captura.isOpened():
            captura = cv2.VideoCapture(self.url)
        if captura.isOpened():
            captura.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return captura

    def _laco(self):
        espera_reconexao = 1.0
        while self._rodando:
            if self._captura is None or not self._captura.isOpened():
                self._captura = self._abrir()
                if not self._captura.isOpened():
                    self.conectada = False
                    print(f"[camera:{self.nome}] sem conexão com {self.url}; "
                          f"nova tentativa em {espera_reconexao:.0f}s")
                    time.sleep(espera_reconexao)
                    espera_reconexao = min(espera_reconexao * 2, 15.0)
                    continue
                self.conectada = True
                espera_reconexao = 1.0
                print(f"[camera:{self.nome}] conectada")

            ok, quadro = self._captura.read()
            if not ok or quadro is None:
                self.conectada = False
                self._captura.release()
                self._captura = None
                continue

            with self._lock:
                self._quadro = quadro
                self._instante_quadro = time.time()
