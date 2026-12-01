import re
from dataclasses import dataclass

import cv2
import httpx

PLACA_ANTIGA = re.compile(r"^[A-Z]{3}\d{4}$")
PLACA_MERCOSUL = re.compile(r"^[A-Z]{3}\d[A-Z]\d{2}$")

LIMIAR_ALTA = 85.0
LIMIAR_MEDIA = 60.0


@dataclass
class Leitura:
    placa: str
    confianca: str
    percentual: float
    caixa: tuple | None


def normalizar(texto):
    placa = (texto or "").upper().replace("-", "").replace(" ", "").strip()
    return placa if PLACA_ANTIGA.match(placa) or PLACA_MERCOSUL.match(placa) else None


def classificar(percentual):
    if percentual >= LIMIAR_ALTA:
        return "ALTA"
    if percentual >= LIMIAR_MEDIA:
        return "MEDIA"
    return "BAIXA"


class ReconhecedorMercosul:
    def __init__(self, url="http://127.0.0.1:8010", tempo_limite=20.0):
        self.url = url.rstrip("/")
        self.tempos = httpx.Timeout(tempo_limite, connect=1.0)

    def disponivel(self):
        try:
            return httpx.get(f"{self.url}/health", timeout=2.0).status_code == 200
        except httpx.HTTPError:
            return False

    def ler(self, quadro):
        ok, jpeg = cv2.imencode(".jpg", quadro, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not ok:
            return []
        resposta = httpx.post(
            f"{self.url}/api/v1/process/image",
            files={"file": ("quadro.jpg", jpeg.tobytes(), "image/jpeg")},
            timeout=self.tempos,
        )
        resposta.raise_for_status()
        dados = resposta.json()

        leituras = {}
        for q in dados.get("frames", []):
            for p in q.get("plates", []):
                placa = normalizar(p.get("text"))
                if not placa:
                    continue
                percentual = float(p.get("confidence") or 0)
                caixa = tuple(int(v) for v in p["bbox"]) if len(p.get("bbox") or []) == 4 else None
                atual = leituras.get(placa)
                if not atual or percentual > atual.percentual:
                    leituras[placa] = Leitura(placa, classificar(percentual), percentual, caixa)
        return sorted(leituras.values(), key=lambda l: l.percentual, reverse=True)
