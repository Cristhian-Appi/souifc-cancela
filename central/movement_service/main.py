import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import base64
import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
import pymysql
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from comum import eventos, seguranca

UNIDADE = os.environ.get("UNIDADE", "videira")

BANCO = {
    "host": os.environ.get("MOVEMENT_DB_HOST", "127.0.0.1"),
    "port": int(os.environ.get("MOVEMENT_DB_PORT", "3308")),
    "database": os.environ.get("MOVEMENT_DB_NAME", "souifc_movement"),
    "user": os.environ.get("MOVEMENT_DB_USER", "movement_svc"),
    "password": os.environ.get("MOVEMENT_DB_PASSWORD", "movement_teste_2026"),
}

ANPR_URL = os.environ.get("ANPR_URL", "http://127.0.0.1:8010").rstrip("/")
ESPERA_DECISAO = float(os.environ.get("ESPERA_DECISAO", "15"))

PLACA_ANTIGA = re.compile(r"^[A-Z]{3}\d{4}$")
PLACA_MERCOSUL = re.compile(r"^[A-Z]{3}\d[A-Z]\d{2}$")

PERFIS_OPERADORES = {"administrador", "vigilante"}

MOTIVOS_INICIAIS = [
    ("MANUAL_INSERT", 1, "Câmera sem visada da placa"),
    ("MANUAL_INSERT", 2, "Placa suja ou danificada"),
    ("MANUAL_INSERT", 3, "Placa ilegível na imagem"),
    ("MANUAL_INSERT", 4, "Câmera fora do ar ou sem imagem"),
    ("MANUAL_INSERT", 5, "Leitura de placas indisponível"),
    ("MANUAL_INSERT", 6, "Veículo parado fora do alcance da câmera"),
    ("MANUAL_INSERT", 7, "Veículo sem placa ou com placa provisória"),
    ("MANUAL_INSERT", 8, "Moto ou veículo de placa pequena"),
    ("MANUAL_INSERT", 9, "Contingência autorizada pela supervisão"),
    ("MANUAL_INSERT", 99, "Outro motivo conferido pelo vigilante"),
]

app = FastAPI(
    title="Movement Service",
    description="Faixas da guarita, passagens, inserção manual e permanência no campus.",
    version="1.0",
)

cliente_mqtt = eventos.ClienteMQTT("movement-service").iniciar()
banco_pronto = threading.Event()

_aguardando = {}
_trava_aguardando = threading.Lock()


def conectar():
    return pymysql.connect(
        **BANCO,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
        connect_timeout=3,
    )


def agora():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def serializar(linha):
    if linha is None:
        return None
    saida = {}
    for chave, valor in linha.items():
        if isinstance(valor, datetime):
            saida[chave] = valor.replace(tzinfo=timezone.utc).isoformat()
        else:
            saida[chave] = valor
    return saida


ESQUEMA = [
    """
    CREATE TABLE IF NOT EXISTS faixas (
        uuid           CHAR(36) PRIMARY KEY,
        codigo         VARCHAR(40) NOT NULL UNIQUE,
        nome           VARCHAR(80) NOT NULL,
        sentido        ENUM('ENTRADA','SAIDA') NOT NULL,
        unidade_codigo VARCHAR(40) NOT NULL,
        ativa          TINYINT NOT NULL DEFAULT 1,
        criado_em      DATETIME(3) NOT NULL
    ) ENGINE=InnoDB
    """,
    """
    CREATE TABLE IF NOT EXISTS motivos (
        contexto  VARCHAR(30) NOT NULL,
        codigo    INT NOT NULL,
        descricao VARCHAR(120) NOT NULL,
        ativo     TINYINT NOT NULL DEFAULT 1,
        PRIMARY KEY (contexto, codigo)
    ) ENGINE=InnoDB
    """,
    """
    CREATE TABLE IF NOT EXISTS passagens (
        uuid             CHAR(36) PRIMARY KEY,
        faixa_uuid       CHAR(36) NOT NULL,
        placa            VARCHAR(7) NOT NULL,
        origem           VARCHAR(30) NOT NULL,
        motivo           VARCHAR(160) NULL,
        operador_uuid    CHAR(36) NULL,
        operador_nome    VARCHAR(120) NULL,
        conferencia_foto VARCHAR(14) NULL,
        placa_lida_foto  VARCHAR(10) NULL,
        status           VARCHAR(30) NOT NULL,
        decisao_motivo   VARCHAR(200) NULL,
        modo             VARCHAR(10) NULL,
        titular_nome     VARCHAR(120) NULL,
        alerta           VARCHAR(40) NULL,
        correlacao_id    CHAR(36) NOT NULL UNIQUE,
        criado_em        DATETIME(3) NOT NULL,
        encerrado_em     DATETIME(3) NULL,
        INDEX idx_passagens_status (status, criado_em),
        CONSTRAINT fk_passagem_faixa FOREIGN KEY (faixa_uuid) REFERENCES faixas(uuid)
    ) ENGINE=InnoDB
    """,
    """
    CREATE TABLE IF NOT EXISTS movimentacoes (
        uuid                  CHAR(36) PRIMARY KEY,
        placa                 VARCHAR(7) NOT NULL,
        unidade_codigo        VARCHAR(40) NOT NULL,
        status                ENUM('DENTRO','ENCERRADA') NOT NULL,
        chave_aberta          VARCHAR(60) NULL UNIQUE,
        titular_nome          VARCHAR(120) NULL,
        entrada_passagem_uuid CHAR(36) NOT NULL,
        saida_passagem_uuid   CHAR(36) NULL,
        entrada_em            DATETIME(3) NOT NULL,
        saida_em              DATETIME(3) NULL,
        versao                INT NOT NULL DEFAULT 1,
        INDEX idx_mov_status (status, entrada_em),
        CONSTRAINT fk_mov_entrada FOREIGN KEY (entrada_passagem_uuid) REFERENCES passagens(uuid),
        CONSTRAINT fk_mov_saida FOREIGN KEY (saida_passagem_uuid) REFERENCES passagens(uuid)
    ) ENGINE=InnoDB
    """,
    """
    CREATE TABLE IF NOT EXISTS outbox (
        evento_id    CHAR(36) PRIMARY KEY,
        topico       VARCHAR(120) NOT NULL,
        carga        TEXT NOT NULL,
        criado_em    DATETIME(3) NOT NULL,
        publicado_em DATETIME(3) NULL
    ) ENGINE=InnoDB
    """,
    """
    CREATE TABLE IF NOT EXISTS eventos_processados (
        evento_id     VARCHAR(64) PRIMARY KEY,
        processado_em DATETIME(3) NOT NULL
    ) ENGINE=InnoDB
    """,
]


def preparar_banco():
    while True:
        try:
            conexao = conectar()
            with conexao.cursor() as cursor:
                for comando in ESQUEMA:
                    cursor.execute(comando)
                cursor.executemany(
                    "INSERT IGNORE INTO motivos (contexto, codigo, descricao) VALUES (%s, %s, %s)",
                    MOTIVOS_INICIAIS,
                )
            conexao.commit()
            conexao.close()
            banco_pronto.set()
            print(f"[movement] banco pronto: mysql://{BANCO['host']}:{BANCO['port']}/{BANCO['database']}")
            return
        except pymysql.MySQLError as erro:
            print(f"[movement] MySQL indisponível ({erro}); nova tentativa em 3s")
            time.sleep(3)


def exigir_banco():
    if not banco_pronto.is_set():
        raise HTTPException(status_code=503, detail="Banco do Movement Service indisponível")


def gravar_na_outbox(cursor, topico, evento):
    cursor.execute(
        "INSERT INTO outbox (evento_id, topico, carga, criado_em) VALUES (%s, %s, %s, %s)",
        (evento["evento_id"], topico, json.dumps(evento, ensure_ascii=False), agora()),
    )


def drenar_outbox():
    while True:
        time.sleep(1.0)
        if not cliente_mqtt.conectado or not banco_pronto.is_set():
            continue
        try:
            conexao = conectar()
            with conexao.cursor() as cursor:
                cursor.execute(
                    "SELECT evento_id, topico, carga FROM outbox WHERE publicado_em IS NULL "
                    "ORDER BY criado_em LIMIT 50"
                )
                for linha in cursor.fetchall():
                    if cliente_mqtt.publicar(linha["topico"], json.loads(linha["carga"])):
                        cursor.execute(
                            "UPDATE outbox SET publicado_em = %s WHERE evento_id = %s",
                            (agora(), linha["evento_id"]),
                        )
            conexao.commit()
            conexao.close()
        except Exception as erro:
            print(f"[movement] falha ao drenar outbox: {erro}")


def evento_movimento(tipo, dados, versao, correlacao_id):
    return eventos.montar_evento(tipo, {"unidade": UNIDADE, **dados}, versao=versao,
                                 correlacao_id=correlacao_id)


def normalizar_placa(texto):
    placa = (texto or "").upper().replace("-", "").replace(" ", "").strip()
    if PLACA_ANTIGA.match(placa) or PLACA_MERCOSUL.match(placa):
        return placa
    return None


def exigir_operador(authorization, perfis=PERFIS_OPERADORES):
    token = (authorization or "").removeprefix("Bearer ").strip()
    payload = seguranca.validar_jwt(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Credencial ausente, inválida ou expirada")
    if payload.get("perfil") not in perfis:
        raise HTTPException(status_code=403, detail="Perfil sem permissão para esta operação")
    return payload


def buscar_faixa(cursor, codigo):
    cursor.execute("SELECT * FROM faixas WHERE codigo = %s", (codigo,))
    return cursor.fetchone()


def buscar_passagem(cursor, uuid_passagem=None, correlacao_id=None):
    if uuid_passagem:
        cursor.execute(
            "SELECT p.*, f.codigo AS faixa_codigo, f.nome AS faixa_nome, f.sentido "
            "FROM passagens p JOIN faixas f ON f.uuid = p.faixa_uuid WHERE p.uuid = %s",
            (uuid_passagem,),
        )
    else:
        cursor.execute(
            "SELECT p.*, f.codigo AS faixa_codigo, f.nome AS faixa_nome, f.sentido "
            "FROM passagens p JOIN faixas f ON f.uuid = p.faixa_uuid WHERE p.correlacao_id = %s",
            (correlacao_id,),
        )
    return cursor.fetchone()


def conferir_foto(placa, imagem, tipo_mime):
    if not ANPR_URL:
        return "INDISPONIVEL", None
    tipo_mime = tipo_mime or "image/jpeg"
    extensao = {"image/png": "png", "image/webp": "webp"}.get(tipo_mime, "jpg")
    try:
        resposta = httpx.post(
            f"{ANPR_URL}/api/v1/process/image",
            files={"file": (f"conferencia.{extensao}", imagem, tipo_mime)},
            timeout=httpx.Timeout(45.0, connect=1.0),
        )
        resposta.raise_for_status()
        dados = resposta.json()
    except (httpx.HTTPError, ValueError):
        return "INDISPONIVEL", None

    lidas = [v.get("plate") for v in dados.get("vehicles", [])]
    lidas += [p.get("text") for q in dados.get("frames", []) for p in q.get("plates", [])]
    lidas = [p for p in (normalizar_placa(t) for t in lidas) if p]
    if not lidas:
        return "NAO_LIDA", None
    if placa in lidas:
        return "CONFERE", placa
    return "DIVERGE", lidas[0]


def faixa_de_entrada_padrao(cursor):
    cursor.execute(
        "SELECT * FROM faixas WHERE sentido = 'ENTRADA' AND ativa = 1 AND unidade_codigo = %s "
        "ORDER BY criado_em LIMIT 1",
        (UNIDADE,),
    )
    return cursor.fetchone()


def ao_receber_percepcao(evento):
    if evento.get("origem") == "insercao_manual" or not banco_pronto.is_set():
        return
    placa = normalizar_placa(evento.get("placa"))
    correlacao_id = evento.get("correlacao_id")
    if not placa or not correlacao_id:
        return

    conexao = conectar()
    try:
        with conexao.cursor() as cursor:
            faixa = (buscar_faixa(cursor, evento["faixa"]) if evento.get("faixa")
                     else faixa_de_entrada_padrao(cursor))
            if not faixa or faixa["sentido"] != "ENTRADA":
                return
            cursor.execute(
                "INSERT IGNORE INTO passagens (uuid, faixa_uuid, placa, origem, status, "
                "correlacao_id, criado_em) VALUES (%s, %s, %s, %s, 'AGUARDANDO_DECISAO', %s, %s)",
                (eventos.novo_id(), faixa["uuid"], placa, evento.get("origem") or "camera",
                 correlacao_id, agora()),
            )
        conexao.commit()
    finally:
        conexao.close()


def ao_receber_comando(comando):
    correlacao_id = comando.get("correlacao_id")
    if not correlacao_id or not banco_pronto.is_set():
        return

    conexao = conectar()
    try:
        with conexao.cursor() as cursor:
            passagem = buscar_passagem(cursor, correlacao_id=correlacao_id)
            if (not passagem or passagem["status"] != "AGUARDANDO_DECISAO"
                    or passagem["sentido"] != "ENTRADA"):
                return

            concedido = comando.get("decisao") == "conceder"
            momento = agora()
            alerta = passagem["alerta"]
            status = "AUTORIZADA" if concedido else "NEGADA"

            if concedido:
                try:
                    movimentacao = eventos.novo_id()
                    cursor.execute(
                        "INSERT INTO movimentacoes (uuid, placa, unidade_codigo, status, "
                        "chave_aberta, titular_nome, entrada_passagem_uuid, entrada_em) "
                        "VALUES (%s, %s, %s, 'DENTRO', %s, %s, %s, %s)",
                        (movimentacao, passagem["placa"], UNIDADE,
                         f"{UNIDADE}:{passagem['placa']}", comando.get("titular"),
                         passagem["uuid"], momento),
                    )
                    gravar_na_outbox(cursor, eventos.TOPICO_MOVIMENTO_ENTRADA, evento_movimento(
                        "movement.entrada",
                        {"movimentacao_uuid": movimentacao, "placa": passagem["placa"],
                         "faixa": passagem["faixa_codigo"], "faixa_nome": passagem["faixa_nome"],
                         "origem": passagem["origem"], "modo": comando.get("modo"),
                         "titular_nome": comando.get("titular"),
                         "ator_uuid": passagem["operador_uuid"]},
                        1, correlacao_id,
                    ))
                except pymysql.err.IntegrityError:
                    alerta = "JA_NO_CAMPUS"
                    gravar_na_outbox(cursor, eventos.TOPICO_MOVIMENTO_EXCECAO, evento_movimento(
                        "movement.excecao",
                        {"placa": passagem["placa"], "faixa": passagem["faixa_codigo"],
                         "alerta": alerta, "ator_uuid": passagem["operador_uuid"]},
                        1, correlacao_id,
                    ))

            cursor.execute(
                "UPDATE passagens SET status = %s, decisao_motivo = %s, modo = %s, "
                "titular_nome = %s, alerta = %s, encerrado_em = %s WHERE uuid = %s",
                (status, comando.get("motivo"), comando.get("modo"), comando.get("titular"),
                 alerta, momento, passagem["uuid"]),
            )
        conexao.commit()
        print(f"[movement] {passagem['placa']} {status} em {passagem['faixa_nome']}"
              f"{' (' + alerta + ')' if alerta else ''}")
    finally:
        conexao.close()

    with _trava_aguardando:
        sinal = _aguardando.get(correlacao_id)
    if sinal:
        sinal.set()


def expirar_sem_decisao():
    while True:
        time.sleep(5)
        if not banco_pronto.is_set():
            continue
        try:
            conexao = conectar()
            with conexao.cursor() as cursor:
                cursor.execute(
                    "UPDATE passagens SET status = 'SEM_DECISAO', encerrado_em = %s, "
                    "decisao_motivo = 'Nenhum comando recebido do Edge Agent' "
                    "WHERE status = 'AGUARDANDO_DECISAO' AND criado_em < %s",
                    (agora(), agora() - timedelta(seconds=ESPERA_DECISAO)),
                )
            conexao.commit()
            conexao.close()
        except Exception as erro:
            print(f"[movement] falha ao expirar passagens: {erro}")


cliente_mqtt.assinar(eventos.TOPICO_PERCEPCAO, ao_receber_percepcao)
cliente_mqtt.assinar(eventos.TOPICO_CANCELA, ao_receber_comando)

threading.Thread(target=preparar_banco, daemon=True).start()
threading.Thread(target=drenar_outbox, daemon=True).start()
threading.Thread(target=expirar_sem_decisao, daemon=True).start()


class PedidoFaixa(BaseModel):
    codigo: str
    nome: str
    sentido: str


class PedidoInsercaoManual(BaseModel):
    placa: str
    codigo_motivo: int
    imagem_base64: Optional[str] = None
    imagem_tipo: Optional[str] = None


@app.post("/movement/faixas", status_code=201, summary="Criar faixa da guarita")
def criar_faixa(pedido: PedidoFaixa, authorization: str = Header(None)):
    exigir_operador(authorization, {"administrador"})
    exigir_banco()
    sentido = pedido.sentido.upper()
    codigo = pedido.codigo.strip().lower()
    if sentido not in ("ENTRADA", "SAIDA"):
        raise HTTPException(status_code=400, detail="Sentido deve ser ENTRADA ou SAIDA")
    if not re.match(r"^[a-z0-9-]{3,40}$", codigo):
        raise HTTPException(status_code=400, detail="Código: 3 a 40 caracteres, a-z, 0-9 e hífen")

    conexao = conectar()
    try:
        with conexao.cursor() as cursor:
            if buscar_faixa(cursor, codigo):
                raise HTTPException(status_code=409, detail=f"Faixa {codigo} já existe")
            faixa = {"uuid": eventos.novo_id(), "codigo": codigo, "nome": pedido.nome.strip(),
                     "sentido": sentido, "unidade_codigo": UNIDADE}
            cursor.execute(
                "INSERT INTO faixas (uuid, codigo, nome, sentido, unidade_codigo, criado_em) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (faixa["uuid"], codigo, faixa["nome"], sentido, UNIDADE, agora()),
            )
        conexao.commit()
    finally:
        conexao.close()
    return faixa


@app.get("/movement/faixas", summary="Listar faixas com a última passagem")
def listar_faixas():
    exigir_banco()
    conexao = conectar()
    try:
        with conexao.cursor() as cursor:
            cursor.execute("SELECT * FROM faixas WHERE ativa = 1 ORDER BY sentido, nome")
            faixas = [serializar(f) for f in cursor.fetchall()]
            for faixa in faixas:
                cursor.execute(
                    "SELECT uuid, placa, status, origem, alerta, criado_em FROM passagens "
                    "WHERE faixa_uuid = %s ORDER BY criado_em DESC LIMIT 1",
                    (faixa["uuid"],),
                )
                faixa["ultima_passagem"] = serializar(cursor.fetchone())
                faixa["topico_cancela"] = (eventos.TOPICO_CANCELA if faixa["sentido"] == "ENTRADA"
                                           else eventos.topico_cancela_faixa(faixa["codigo"]))
    finally:
        conexao.close()
    return faixas


@app.get("/movement/motivos", summary="Catálogo de motivos por contexto")
def listar_motivos(contexto: str = "MANUAL_INSERT"):
    exigir_banco()
    conexao = conectar()
    try:
        with conexao.cursor() as cursor:
            cursor.execute(
                "SELECT codigo, descricao FROM motivos WHERE contexto = %s AND ativo = 1 "
                "ORDER BY codigo",
                (contexto,),
            )
            return cursor.fetchall()
    finally:
        conexao.close()


@app.post("/movement/faixas/{codigo}/insercoes-manuais", status_code=201,
          summary="Inserção manual de placa (contingência)")
def inserir_manual(codigo: str, pedido: PedidoInsercaoManual, authorization: str = Header(None)):
    operador = exigir_operador(authorization)
    exigir_banco()

    placa = normalizar_placa(pedido.placa)
    if not placa:
        raise HTTPException(status_code=400,
                            detail=f"Placa inválida '{pedido.placa}'. Use ABC1234 ou ABC1D23.")

    conexao = conectar()
    try:
        with conexao.cursor() as cursor:
            faixa = buscar_faixa(cursor, codigo)
            cursor.execute(
                "SELECT codigo, descricao FROM motivos WHERE contexto = 'MANUAL_INSERT' "
                "AND codigo = %s AND ativo = 1",
                (pedido.codigo_motivo,),
            )
            motivo = cursor.fetchone()
    finally:
        conexao.close()

    if not faixa or not faixa["ativa"]:
        raise HTTPException(status_code=404, detail=f"Faixa {codigo} não encontrada")
    if not motivo:
        raise HTTPException(status_code=400, detail="Código de motivo inexistente ou inativo")

    conferencia, placa_lida = None, None
    if pedido.imagem_base64:
        try:
            imagem = base64.b64decode(pedido.imagem_base64.split(",")[-1], validate=True)
        except ValueError:
            raise HTTPException(status_code=400, detail="Imagem em base64 inválida")
        if len(imagem) > 15 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Imagem acima de 15 MB")
        conferencia, placa_lida = conferir_foto(placa, imagem, pedido.imagem_tipo)

    contexto = {
        "placa": placa,
        "faixa": faixa,
        "motivo": f"{motivo['codigo']} · {motivo['descricao']}",
        "operador": operador,
        "conferencia": conferencia,
        "placa_lida": placa_lida,
    }
    if faixa["sentido"] == "ENTRADA":
        return _entrada_manual(contexto)
    return _saida_manual(contexto)


def _inserir_passagem(cursor, ctx, status, alerta=None, decisao_motivo=None):
    passagem = {"uuid": eventos.novo_id(), "correlacao_id": eventos.novo_id()}
    cursor.execute(
        "INSERT INTO passagens (uuid, faixa_uuid, placa, origem, motivo, operador_uuid, "
        "operador_nome, conferencia_foto, placa_lida_foto, status, alerta, decisao_motivo, "
        "correlacao_id, criado_em, encerrado_em) "
        "VALUES (%s, %s, %s, 'insercao_manual', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (passagem["uuid"], ctx["faixa"]["uuid"], ctx["placa"], ctx["motivo"],
         ctx["operador"].get("sub"), ctx["operador"].get("nome"), ctx["conferencia"],
         ctx["placa_lida"], status, alerta, decisao_motivo, passagem["correlacao_id"], agora(),
         None if status == "AGUARDANDO_DECISAO" else agora()),
    )
    return passagem


def _ler_passagem(uuid_passagem):
    conexao = conectar()
    try:
        with conexao.cursor() as cursor:
            return serializar(buscar_passagem(cursor, uuid_passagem=uuid_passagem))
    finally:
        conexao.close()


def _entrada_manual(ctx):
    alerta = "FOTO_DIVERGENTE" if ctx["conferencia"] == "DIVERGE" else None
    conexao = conectar()
    try:
        with conexao.cursor() as cursor:
            passagem = _inserir_passagem(cursor, ctx, "AGUARDANDO_DECISAO", alerta)
        conexao.commit()
    finally:
        conexao.close()

    sinal = threading.Event()
    with _trava_aguardando:
        _aguardando[passagem["correlacao_id"]] = sinal

    evento = {
        "evento_id": eventos.novo_id(),
        "correlacao_id": passagem["correlacao_id"],
        "ocorrido_em": eventos.agora_iso(),
        "unidade": UNIDADE,
        "placa": ctx["placa"],
        "confianca": "MANUAL",
        "origem": "insercao_manual",
        "faixa": ctx["faixa"]["codigo"],
    }
    try:
        publicado = cliente_mqtt.conectado and cliente_mqtt.publicar(eventos.TOPICO_PERCEPCAO, evento)
        if not publicado:
            conexao = conectar()
            with conexao.cursor() as cursor:
                cursor.execute(
                    "UPDATE passagens SET status = 'FALHA_PUBLICACAO', encerrado_em = %s, "
                    "decisao_motivo = 'Broker indisponível: abrir manualmente e registrar ocorrência' "
                    "WHERE uuid = %s",
                    (agora(), passagem["uuid"]),
                )
            conexao.commit()
            conexao.close()
        else:
            sinal.wait(timeout=6.0)
    finally:
        with _trava_aguardando:
            _aguardando.pop(passagem["correlacao_id"], None)

    return _ler_passagem(passagem["uuid"])


def _saida_manual(ctx):
    placa = ctx["placa"]
    faixa = ctx["faixa"]
    conexao = conectar()
    abrir = False
    try:
        with conexao.cursor() as cursor:
            if ctx["conferencia"] == "DIVERGE":
                passagem = _inserir_passagem(
                    cursor, ctx, "EXCECAO", "FOTO_DIVERGENTE",
                    f"Foto mostra {ctx['placa_lida']}, não {placa}: conferir antes de liberar",
                )
                alerta = "FOTO_DIVERGENTE"
            else:
                cursor.execute(
                    "SELECT * FROM movimentacoes WHERE chave_aberta = %s FOR UPDATE",
                    (f"{UNIDADE}:{placa}",),
                )
                aberta = cursor.fetchone()
                if not aberta:
                    passagem = _inserir_passagem(
                        cursor, ctx, "EXCECAO", "SAIDA_SEM_ENTRADA",
                        "Nenhuma entrada aberta para esta placa: cancela mantida fechada",
                    )
                    alerta = "SAIDA_SEM_ENTRADA"
                else:
                    passagem = _inserir_passagem(
                        cursor, ctx, "SAIDA_REGISTRADA", None,
                        "Saída conciliada com a entrada registrada",
                    )
                    momento = agora()
                    cursor.execute(
                        "UPDATE movimentacoes SET status = 'ENCERRADA', chave_aberta = NULL, "
                        "saida_passagem_uuid = %s, saida_em = %s, versao = versao + 1 "
                        "WHERE uuid = %s",
                        (passagem["uuid"], momento, aberta["uuid"]),
                    )
                    permanencia = round((momento - aberta["entrada_em"]).total_seconds() / 60, 1)
                    gravar_na_outbox(cursor, eventos.TOPICO_MOVIMENTO_SAIDA, evento_movimento(
                        "movement.saida",
                        {"movimentacao_uuid": aberta["uuid"], "placa": placa,
                         "faixa": faixa["codigo"], "faixa_nome": faixa["nome"],
                         "permanencia_min": permanencia, "titular_nome": aberta["titular_nome"],
                         "ator_uuid": ctx["operador"].get("sub")},
                        aberta["versao"] + 1, passagem["correlacao_id"],
                    ))
                    alerta = None
                    abrir = True

            if alerta:
                gravar_na_outbox(cursor, eventos.TOPICO_MOVIMENTO_EXCECAO, evento_movimento(
                    "movement.excecao",
                    {"placa": placa, "faixa": faixa["codigo"], "alerta": alerta,
                     "ator_uuid": ctx["operador"].get("sub")},
                    1, passagem["correlacao_id"],
                ))
        conexao.commit()
    finally:
        conexao.close()

    if abrir:
        cliente_mqtt.publicar(eventos.topico_cancela_faixa(faixa["codigo"]), {
            "placa": placa,
            "faixa": faixa["codigo"],
            "decisao": "conceder",
            "acao": "ABRIR",
            "motivo": "Saída conciliada com a entrada registrada",
            "correlacao_id": passagem["correlacao_id"],
            "ocorrido_em": eventos.agora_iso(),
        }, reter=False)
    return _ler_passagem(passagem["uuid"])


@app.get("/movement/passagens", summary="Listar passagens")
def listar_passagens(faixa: str = None, correlacao_id: str = None, placa: str = None,
                     limite: int = 50):
    exigir_banco()
    filtros, valores = [], []
    if faixa:
        filtros.append("f.codigo = %s")
        valores.append(faixa)
    if correlacao_id:
        filtros.append("p.correlacao_id = %s")
        valores.append(correlacao_id)
    if placa:
        filtros.append("p.placa = %s")
        valores.append(placa.upper())
    onde = ("WHERE " + " AND ".join(filtros)) if filtros else ""
    conexao = conectar()
    try:
        with conexao.cursor() as cursor:
            cursor.execute(
                "SELECT p.*, f.codigo AS faixa_codigo, f.nome AS faixa_nome, f.sentido "
                f"FROM passagens p JOIN faixas f ON f.uuid = p.faixa_uuid {onde} "
                "ORDER BY p.criado_em DESC LIMIT %s",
                (*valores, min(max(limite, 1), 500)),
            )
            return [serializar(l) for l in cursor.fetchall()]
    finally:
        conexao.close()


@app.get("/movement/passagens/{uuid_passagem}", summary="Consultar passagem")
def obter_passagem(uuid_passagem: str):
    exigir_banco()
    passagem = _ler_passagem(uuid_passagem)
    if not passagem:
        raise HTTPException(status_code=404, detail="Passagem não encontrada")
    return passagem


@app.get("/movement/movimentacoes", summary="Listar permanências")
def listar_movimentacoes(status: str = None, placa: str = None, limite: int = 100):
    exigir_banco()
    filtros, valores = [], []
    if status:
        filtros.append("status = %s")
        valores.append(status.upper())
    if placa:
        filtros.append("placa = %s")
        valores.append(placa.upper())
    onde = ("WHERE " + " AND ".join(filtros)) if filtros else ""
    conexao = conectar()
    try:
        with conexao.cursor() as cursor:
            cursor.execute(
                f"SELECT * FROM movimentacoes {onde} ORDER BY entrada_em DESC LIMIT %s",
                (*valores, min(max(limite, 1), 500)),
            )
            return [serializar(l) for l in cursor.fetchall()]
    finally:
        conexao.close()


@app.get("/movement/resumo", summary="Indicadores do dia (UTC)")
def resumo():
    exigir_banco()
    inicio = agora().replace(hour=0, minute=0, second=0, microsecond=0)
    conexao = conectar()
    try:
        with conexao.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) AS n FROM movimentacoes WHERE status = 'DENTRO'")
            no_campus = cursor.fetchone()["n"]
            cursor.execute(
                "SELECT status, COUNT(*) AS n FROM passagens WHERE criado_em >= %s GROUP BY status",
                (inicio,),
            )
            por_status = {l["status"]: l["n"] for l in cursor.fetchall()}
            cursor.execute(
                "SELECT COUNT(*) AS n FROM passagens WHERE criado_em >= %s "
                "AND origem = 'insercao_manual'",
                (inicio,),
            )
            manuais = cursor.fetchone()["n"]
    finally:
        conexao.close()
    return {"no_campus": no_campus, "passagens_hoje": por_status, "manuais_hoje": manuais}


@app.get("/movement/outbox", summary="Estado da outbox (diagnóstico)")
def estado_outbox():
    exigir_banco()
    conexao = conectar()
    try:
        with conexao.cursor() as cursor:
            cursor.execute(
                "SELECT SUM(publicado_em IS NULL) AS pendentes, "
                "SUM(publicado_em IS NOT NULL) AS publicados FROM outbox"
            )
            linha = cursor.fetchone()
    finally:
        conexao.close()
    return {"pendentes": int(linha["pendentes"] or 0), "publicados": int(linha["publicados"] or 0)}


@app.get("/health")
def saude():
    return {
        "status": "ok",
        "servico": "movement-service",
        "banco": f"mysql:{BANCO['database']}",
        "banco_ok": banco_pronto.is_set(),
        "broker": cliente_mqtt.conectado,
        "anpr": bool(ANPR_URL),
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8007, log_level="warning")
