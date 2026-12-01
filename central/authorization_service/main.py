import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from fastapi import FastAPI, HTTPException
from typing import Optional

from pydantic import BaseModel

from comum import eventos
from comum.banco import caminho, conectar
from comum.regras import avaliar_acesso

BANCO = caminho("authz.db")
UNIDADE = os.environ.get("UNIDADE", "videira")

app = FastAPI(
    title="Authorization Service",
    description="Decide a liberação do acesso aplicando as regras de autorização.",
    version="2.0",
)

cliente_mqtt = eventos.ClienteMQTT("authorization-service").iniciar()
consumidor = eventos.ConsumidorIdempotente(BANCO)


def criar_esquema():
    conexao = conectar(BANCO)
    conexao.executescript(
        f"""
        CREATE TABLE IF NOT EXISTS unidades (
            codigo             TEXT PRIMARY KEY,
            nome               TEXT NOT NULL,
            horario_abertura   TEXT NOT NULL DEFAULT '06:00',
            horario_fechamento TEXT NOT NULL DEFAULT '22:00',
            restricao_horario  INTEGER NOT NULL DEFAULT 0
        );

        -- RÉPLICA DE LEITURA. Desnormalizada de propósito: carrega nome e
        -- perfil do titular, que pertencem ao contexto de Identidade, para
        -- que a decisão não dependa de outro serviço estar no ar.
        CREATE TABLE IF NOT EXISTS veiculos_replica (
            veiculo_uuid      TEXT PRIMARY KEY,
            placa             TEXT UNIQUE NOT NULL,
            titular_uuid      TEXT,               -- OPACO
            titular_nome      TEXT,
            titular_perfil    TEXT,
            titular_cargo     TEXT,
            titular_matricula TEXT,
            unidade_codigo    TEXT NOT NULL,
            status            TEXT NOT NULL,
            suspenso_ate      TEXT,
            valido_ate        TEXT,
            ativo             INTEGER NOT NULL DEFAULT 1,
            versao            INTEGER NOT NULL DEFAULT 1,
            atualizado_em     TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS log_acessos (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            placa          TEXT NOT NULL,
            autorizado     INTEGER NOT NULL,
            motivo         TEXT,
            confianca      TEXT,
            modo           TEXT NOT NULL DEFAULT 'ONLINE',
            unidade_codigo TEXT,
            titular_nome   TEXT,
            correlacao_id  TEXT,
            timestamp      TEXT NOT NULL
        );

        {eventos.SQL_EVENTOS_PROCESSADOS};

        INSERT OR IGNORE INTO unidades (codigo, nome, horario_abertura, horario_fechamento,
                                        restricao_horario)
        VALUES ('videira', 'Campus Videira', '06:00', '22:00', 0);
        """
    )
    conexao.commit()
    conexao.close()


criar_esquema()


def versao_na_replica(conexao, evento):
    linha = conexao.execute(
        "SELECT versao FROM veiculos_replica WHERE veiculo_uuid = ?",
        (evento["dados"]["veiculo_uuid"],),
    ).fetchone()
    return linha["versao"] if linha else None


def aplicar_na_replica(conexao, evento):
    d = evento["dados"]
    conexao.execute(
        """
        INSERT INTO veiculos_replica
            (veiculo_uuid, placa, titular_uuid, titular_nome, titular_perfil, titular_cargo,
             titular_matricula, unidade_codigo, status, suspenso_ate, valido_ate, ativo,
             versao, atualizado_em)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(veiculo_uuid) DO UPDATE SET
            placa=excluded.placa, titular_uuid=excluded.titular_uuid,
            titular_nome=excluded.titular_nome, titular_perfil=excluded.titular_perfil,
            titular_cargo=excluded.titular_cargo, titular_matricula=excluded.titular_matricula,
            unidade_codigo=excluded.unidade_codigo, status=excluded.status,
            suspenso_ate=excluded.suspenso_ate, valido_ate=excluded.valido_ate,
            ativo=excluded.ativo, versao=excluded.versao, atualizado_em=excluded.atualizado_em
        """,
        (
            d["veiculo_uuid"], d["placa"], d.get("titular_uuid"), d.get("titular_nome"),
            d.get("titular_perfil"), d.get("titular_cargo"), d.get("titular_matricula"),
            d["unidade_codigo"], d["status"], d.get("suspenso_ate"), d.get("valido_ate"),
            d.get("ativo", 1), evento["versao"], eventos.agora_iso(),
        ),
    )
    print(f"[authz] réplica atualizada: {d['placa']} v{evento['versao']} ({evento['tipo']})")


def ao_receber_evento_veiculo(evento):
    consumidor.processar(evento, aplicar_na_replica, versao_na_replica)


for topico in (
    eventos.TOPICO_VEICULO_CADASTRADO,
    eventos.TOPICO_VEICULO_ALTERADO,
    eventos.TOPICO_VEICULO_SUSPENSO,
    eventos.TOPICO_VEICULO_REMOVIDO,
):
    cliente_mqtt.assinar(topico, ao_receber_evento_veiculo)


class PedidoRegistro(BaseModel):
    placa: str
    autorizado: bool
    motivo: str
    modo: str = "OFFLINE"
    confianca: Optional[str] = None
    titular_nome: Optional[str] = None
    correlacao_id: Optional[str] = None


def carregar_veiculo(placa):
    conexao = conectar(BANCO)
    linha = conexao.execute(
        "SELECT * FROM veiculos_replica WHERE placa = ?", (placa.upper(),)
    ).fetchone()
    conexao.close()
    return dict(linha) if linha else None


def carregar_unidade(codigo):
    conexao = conectar(BANCO)
    linha = conexao.execute("SELECT * FROM unidades WHERE codigo = ?", (codigo,)).fetchone()
    conexao.close()
    return dict(linha) if linha else None


@app.get("/authz/decisoes", summary="Avaliar a autorização de uma placa")
def decidir(placa: str, unidade: str = None, correlacao_id: str = None, confianca: str = None):
    unidade = unidade or UNIDADE
    veiculo = carregar_veiculo(placa)
    politica = carregar_unidade(unidade)

    decisao = avaliar_acesso(veiculo, politica, unidade)
    decisao["placa"] = placa.upper()
    decisao["modo"] = "ONLINE"
    decisao["correlacao_id"] = correlacao_id or eventos.novo_id()

    registrar(
        PedidoRegistro(
            placa=placa.upper(),
            autorizado=decisao["autorizado"],
            motivo=decisao["motivo"],
            modo="ONLINE",
            confianca=confianca,
            titular_nome=decisao.get("titular"),
            correlacao_id=decisao["correlacao_id"],
        )
    )
    return decisao


@app.post("/authz/decisoes/registro", summary="Registrar decisão tomada na borda")
def registrar(pedido: PedidoRegistro):
    conexao = conectar(BANCO)
    conexao.execute(
        "INSERT INTO log_acessos (placa, autorizado, motivo, confianca, modo, unidade_codigo, "
        "titular_nome, correlacao_id, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            pedido.placa, 1 if pedido.autorizado else 0, pedido.motivo, pedido.confianca,
            pedido.modo, UNIDADE, pedido.titular_nome, pedido.correlacao_id,
            eventos.agora_iso(),
        ),
    )
    conexao.commit()
    conexao.close()

    cliente_mqtt.publicar(
        eventos.TOPICO_DECISAO,
        eventos.montar_evento(
            "authz.decisao",
            {
                "placa": pedido.placa,
                "autorizado": pedido.autorizado,
                "motivo": pedido.motivo,
                "modo": pedido.modo,
                "unidade": UNIDADE,
                "titular_nome": pedido.titular_nome,
            },
            correlacao_id=pedido.correlacao_id,
        ),
    )
    return {"ok": True}


@app.get("/authz/decisoes/historico", summary="Listar decisões registradas")
def historico(limite: int = 100, placa: str = None):
    conexao = conectar(BANCO)
    if placa:
        linhas = conexao.execute(
            "SELECT * FROM log_acessos WHERE placa = ? ORDER BY id DESC LIMIT ?",
            (placa.upper(), limite),
        ).fetchall()
    else:
        linhas = conexao.execute(
            "SELECT * FROM log_acessos ORDER BY id DESC LIMIT ?", (limite,)
        ).fetchall()
    conexao.close()
    return [dict(linha) for linha in linhas]


class PedidoPolitica(BaseModel):
    horario_abertura: Optional[str] = None
    horario_fechamento: Optional[str] = None
    restricao_horario: Optional[bool] = None


@app.get("/authz/unidades/{codigo}", summary="Consultar política da unidade")
def obter_unidade(codigo: str):
    unidade = carregar_unidade(codigo)
    if not unidade:
        raise HTTPException(status_code=404, detail="Unidade não encontrada")
    return unidade


@app.patch("/authz/unidades/{codigo}", summary="Alterar política da unidade")
def alterar_unidade(codigo: str, pedido: PedidoPolitica):
    unidade = carregar_unidade(codigo)
    if not unidade:
        raise HTTPException(status_code=404, detail="Unidade não encontrada")

    novo = {
        "horario_abertura": pedido.horario_abertura or unidade["horario_abertura"],
        "horario_fechamento": pedido.horario_fechamento or unidade["horario_fechamento"],
        "restricao_horario": (
            int(pedido.restricao_horario)
            if pedido.restricao_horario is not None
            else unidade["restricao_horario"]
        ),
    }

    conexao = conectar(BANCO)
    conexao.execute(
        "UPDATE unidades SET horario_abertura = ?, horario_fechamento = ?, "
        "restricao_horario = ? WHERE codigo = ?",
        (novo["horario_abertura"], novo["horario_fechamento"], novo["restricao_horario"], codigo),
    )
    conexao.commit()
    conexao.close()

    cliente_mqtt.publicar(
        eventos.TOPICO_POLITICA,
        eventos.montar_evento("authz.politica", {"codigo": codigo, **novo}, versao=1),
    )
    return {"codigo": codigo, **novo}


@app.get("/authz/replica", summary="Estado da réplica (diagnóstico)")
def estado_replica():
    conexao = conectar(BANCO)
    total = conexao.execute("SELECT COUNT(*) AS n FROM veiculos_replica").fetchone()["n"]
    processados = conexao.execute(
        "SELECT COUNT(*) AS n FROM eventos_processados"
    ).fetchone()["n"]
    conexao.close()
    return {"veiculos_na_replica": total, "eventos_processados": processados}


@app.get("/health")
def saude():
    return {
        "status": "ok",
        "servico": "authorization-service",
        "banco": os.path.basename(BANCO),
        "broker": cliente_mqtt.conectado,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8003, log_level="warning")
