import os
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(AQUI))
sys.path.insert(0, RAIZ)
sys.path.insert(0, AQUI)

import argparse
import threading
import time
import unicodedata

import cv2

from camera import CameraIP
from comum import eventos
from publicador import Publicador
from reconhecedor import ReconhecedorMercosul
from votacao import JanelaVotacao

IDADE_MAXIMA = 1.0
PASTA_EVIDENCIAS = os.path.join(RAIZ, "evidencias")


class FonteArquivo:

    def __init__(self, caminho):
        self.caminho = caminho
        self.conectada = False
        self._imagem = cv2.imread(caminho)
        self._video = None if self._imagem is not None else cv2.VideoCapture(caminho)

    def iniciar(self):
        self.conectada = self._imagem is not None or self._video.isOpened()
        return self

    def ler(self):
        if self._imagem is not None:
            return self._imagem.copy(), 0.0
        ok, quadro = self._video.read()
        if not ok:
            self._video.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, quadro = self._video.read()
        return (quadro, 0.0) if ok else (None, None)

    def parar(self):
        if self._video is not None:
            self._video.release()


class Percepcao:
    def __init__(self, fonte, publicador, reconhecedor, votacao, fps):
        self.fonte = fonte
        self.publicador = publicador
        self.reconhecedor = reconhecedor
        self.votacao = votacao
        self.intervalo = 1.0 / fps
        self.rodando = True

        self.trava = threading.Lock()
        self.ultimas_leituras = []
        self.situacao = "aguardando veículo"
        self.ultimo_evento = None
        self.ultima_decisao = None
        self.publicados = 0
        self.quadros_processados = 0
        self.ms_por_quadro = 0

        self.publicador.cliente.assinar(eventos.TOPICO_CANCELA, self._ao_receber_comando)

    def _ao_receber_comando(self, comando):
        with self.trava:
            if self.ultimo_evento and comando.get("correlacao_id") == self.ultimo_evento["correlacao_id"]:
                self.ultima_decisao = comando
        cor = "AUTORIZADO" if comando.get("decisao") == "conceder" else "NEGADO"
        if self.ultima_decisao is comando:
            print(f"[percepcao] decisão da borda: {comando.get('placa')} {cor} "
                  f"[{comando.get('modo')}] {comando.get('motivo')}: {comando.get('titular') or ''}")

    def laco_reconhecimento(self):
        while self.rodando:
            inicio = time.time()
            quadro, idade = self.fonte.ler()
            if quadro is None or idade is None or idade > IDADE_MAXIMA:
                time.sleep(0.05)
                continue
            try:
                leituras = self.reconhecedor.ler(quadro)
            except Exception as erro:
                with self.trava:
                    self.situacao = f"reconhecedor indisponível: {type(erro).__name__}"
                time.sleep(1.0)
                continue

            validas = [l for l in leituras if l.confianca != "BAIXA"]
            with self.trava:
                self.ultimas_leituras = leituras
                self.quadros_processados += 1
                self.ms_por_quadro = int((time.time() - inicio) * 1000)

            if not validas:
                self.votacao.registrar_ausencia()
                with self.trava:
                    self.situacao = ("placa com leitura BAIXA (descartada)" if leituras
                                     else "nenhuma placa no quadro")
            else:
                melhor = validas[0]
                resultado = self.votacao.votar(melhor.placa, melhor.confianca)
                with self.trava:
                    self.situacao = self.votacao.estado() if not resultado else "publicando"
                if resultado:
                    self._publicar(resultado, quadro, melhor)

            restante = self.intervalo - (time.time() - inicio)
            if restante > 0:
                time.sleep(restante)

    def _publicar(self, resultado, quadro, leitura):
        evidencia = salvar_recorte(quadro, leitura)
        evento = self.publicador.publicar(resultado["placa"], resultado["confianca"], evidencia)
        with self.trava:
            if evento:
                self.ultimo_evento = evento
                self.ultima_decisao = None
                self.publicados += 1
                self.situacao = f"publicado {resultado['placa']}: aguardando o veículo sair"
            else:
                self.situacao = "broker indisponível: evento NÃO publicado"
        if evento:
            print(f"[percepcao] EVENTO {resultado['placa']} confiança {resultado['confianca']} "
                  f"({resultado['votos']}/{resultado['total_votos']} votos, "
                  f"{resultado['confirmacoes']} confirmações) "
                  f"faixa {self.publicador.faixa} corr {evento['correlacao_id'][:8]} "
                  f"evidência {evidencia}")


def salvar_recorte(quadro, leitura):
    if not leitura.caixa:
        return None
    x1, y1, x2, y2 = leitura.caixa
    margem_x, margem_y = int((x2 - x1) * 0.1), int((y2 - y1) * 0.2)
    altura, largura = quadro.shape[:2]
    recorte = quadro[max(0, y1 - margem_y):min(altura, y2 + margem_y),
                     max(0, x1 - margem_x):min(largura, x2 + margem_x)]
    if recorte.size == 0:
        return None
    os.makedirs(PASTA_EVIDENCIAS, exist_ok=True)
    nome = f"{int(time.time())}_{leitura.placa}_{eventos.novo_id()[:8]}.jpg"
    cv2.imwrite(os.path.join(PASTA_EVIDENCIAS, nome), recorte)
    return f"evidencias/{nome}"


def desenhar(quadro, p):
    with p.trava:
        leituras = list(p.ultimas_leituras)
        situacao, decisao, evento = p.situacao, p.ultima_decisao, p.ultimo_evento
        info = f"{p.quadros_processados} quadros | {p.ms_por_quadro} ms/quadro | {p.publicados} evento(s)"

    for l in leituras:
        if l.caixa:
            cor = {"ALTA": (60, 180, 60), "MEDIA": (0, 200, 230)}.get(l.confianca, (60, 60, 220))
            cv2.rectangle(quadro, l.caixa[:2], l.caixa[2:], cor, 3)
            cv2.putText(quadro, f"{l.placa} {l.percentual:.0f}% {l.confianca}",
                        (l.caixa[0], max(25, l.caixa[1] - 10)), cv2.FONT_HERSHEY_SIMPLEX, 0.8, cor, 2)

    altura, largura = quadro.shape[:2]
    escala = min(1.0, 1280 / largura, 720 / altura)
    if escala < 1.0:
        quadro = cv2.resize(quadro, (int(largura * escala), int(altura * escala)))
    largura = quadro.shape[1]

    cv2.rectangle(quadro, (0, 0), (largura, 70), (30, 30, 30), -1)
    cv2.putText(quadro, sem_acento(f"SouIFC percepcao | faixa {p.publicador.faixa} | {situacao}"),
                (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2)
    cv2.putText(quadro, info, (12, 56), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (200, 200, 200), 1)

    if evento:
        if decisao:
            ok = decisao.get("decisao") == "conceder"
            texto = (f"{decisao.get('placa')}: {'AUTORIZADO' if ok else 'NEGADO'} "
                     f"[{decisao.get('modo')}] {decisao.get('titular') or decisao.get('motivo')}")
            cor = (40, 150, 40) if ok else (40, 40, 200)
        else:
            texto, cor = f"{evento['placa']}: aguardando decisao do Edge Agent...", (0, 150, 220)
        altura = quadro.shape[0]
        cv2.rectangle(quadro, (0, altura - 50), (largura, altura), cor, -1)
        cv2.putText(quadro, sem_acento(texto), (12, altura - 17), cv2.FONT_HERSHEY_SIMPLEX, 0.75,
                    (255, 255, 255), 2)
    return quadro


def sem_acento(texto):
    return unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")


def abrir_fonte(fonte):
    if fonte.isdigit():
        return CameraIP(int(fonte), nome=f"webcam{fonte}").iniciar()
    if os.path.exists(fonte):
        return FonteArquivo(fonte).iniciar()
    return CameraIP(fonte, nome="celular").iniciar()


def main():
    parser = argparse.ArgumentParser(description="Percepção SouIFC: câmera → evento de placa")
    parser.add_argument("--fonte", required=True,
                        help="URL do celular (ex.: http://IP:4747/video), índice da webcam (0) ou arquivo")
    parser.add_argument("--faixa", default="entrada-01", help="código da faixa (padrão entrada-01)")
    parser.add_argument("--anpr", default=os.environ.get("ANPR_URL", "http://127.0.0.1:8010"))
    parser.add_argument("--fps", type=float, default=2.0, help="quadros reconhecidos por segundo")
    parser.add_argument("--votos", type=int, default=3, help="votos mínimos (ALTA vale 2)")
    parser.add_argument("--confirmacoes", type=int, default=2,
                        help="rodadas de votação seguidas que a placa precisa vencer (padrão 2)")
    parser.add_argument("--carencia", type=float, default=20.0,
                        help="segundos sem ver a placa para ela poder disparar de novo")
    parser.add_argument("--sem-janela", action="store_true", help="não abre a janela de vídeo")
    parser.add_argument("--duracao", type=float, default=0, help="encerra após N segundos (testes)")
    args = parser.parse_args()

    origem = "camera_ip" if not os.path.exists(args.fonte) else "camera_simulada_arquivo"
    reconhecedor = ReconhecedorMercosul(args.anpr)
    print("=" * 62)
    print(f"  Percepção SouIFC: faixa {args.faixa}")
    print(f"  Fonte:        {args.fonte}")
    print(f"  Reconhecedor: {args.anpr} ({'no ar' if reconhecedor.disponivel() else 'FORA DO AR'})")
    print(f"  Publica em:   {eventos.TOPICO_PERCEPCAO} (broker {eventos.BROKER_HOST}:{eventos.BROKER_PORTA})")
    print("  Janela: tecla q encerra")
    print("=" * 62)

    publicador = Publicador(args.faixa, origem=origem, fonte=args.fonte)
    if not publicador.iniciar():
        print("[percepcao] broker MQTT indisponível: confira MQTT_HOST/MQTT_PORT")
        return 1

    fonte = abrir_fonte(args.fonte)
    votacao = JanelaVotacao(votos_minimos=args.votos, carencia_segundos=args.carencia,
                            confirmacoes=args.confirmacoes)
    percepcao = Percepcao(fonte, publicador, reconhecedor, votacao, args.fps)
    threading.Thread(target=percepcao.laco_reconhecimento, daemon=True).start()

    inicio = time.time()
    try:
        while True:
            if args.duracao and time.time() - inicio > args.duracao:
                break
            if args.sem_janela:
                time.sleep(0.2)
                continue
            quadro, _ = fonte.ler()
            if quadro is None:
                time.sleep(0.05)
                continue
            cv2.imshow("SouIFC - percepcao (q encerra)", desenhar(quadro, percepcao))
            if cv2.waitKey(30) & 0xFF == ord("q"):
                break
    except KeyboardInterrupt:
        pass
    finally:
        percepcao.rodando = False
        fonte.parar()
        publicador.encerrar()
        cv2.destroyAllWindows()
        print(f"[percepcao] encerrada: {percepcao.quadros_processados} quadros, "
              f"{percepcao.publicados} evento(s) publicado(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
