import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import re

import httpx
from fastapi import FastAPI, HTTPException
from typing import Optional

from pydantic import BaseModel

from comum import eventos
from comum.banco import caminho, conectar

BANCO = caminho("vehicle.db")
IDENTITY = os.environ.get("IDENTITY_URL", "http://127.0.0.1:8001")
TEMPOS = httpx.Timeout(3.0, connect=0.5)

PLACA_ANTIGA = re.compile(r"^[A-Z]{3}\d{4}$")
PLACA_MERCOSUL = re.compile(r"^[A-Z]{3}\d[A-Z]\d{2}$")

app = FastAPI(
    title="Vehicle Service",
    description="Mantém o vínculo entre pessoa e veículo e o histórico de alterações.",
    version="2.0",
)

cliente_mqtt = eventos.ClienteMQTT("vehicle-service").iniciar()


def criar_esquema():
    conexao = conectar(BANCO)
    conexao.executescript(
        f"""
        CREATE TABLE IF NOT EXISTS veiculos (
            uuid           TEXT PRIMARY KEY,
            placa          TEXT UNIQUE NOT NULL,
            titular_uuid   TEXT NOT NULL,          -- OPACO: sem FK, sem join
            modelo         TEXT,
            cor            TEXT,
            observacoes    TEXT,
            unidade_codigo TEXT NOT NULL DEFAULT 'videira',
            status         TEXT NOT NULL DEFAULT 'ativo',
            suspenso_ate   TEXT,
            valido_ate     TEXT,
            ativo          INTEGER NOT NULL DEFAULT 1,
            versao         INTEGER NOT NULL DEFAULT 1,
            criado_em      TEXT NOT NULL,
            atualizado_em  TEXT NOT NULL
        );

        -- FK INTERNA: histórico pertence ao mesmo serviço que veiculos.
        CREATE TABLE IF NOT EXISTS veiculos_historico (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            veiculo_uuid TEXT NOT NULL REFERENCES veiculos(uuid) ON DELETE CASCADE,
            placa        TEXT NOT NULL,
            acao         TEXT NOT NULL,
            ator_uuid    TEXT,                     -- OPACO
            detalhes     TEXT,
            timestamp    TEXT NOT NULL
        );

        {eventos.SQL_OUTBOX};
        """
    )
    conexao.commit()
    conexao.close()


criar_esquema()
eventos.publicar_da_outbox(BANCO, cliente_mqtt)


class PedidoVeiculo(BaseModel):
    placa: str
    titular_uuid: str
    modelo: str = ""
    cor: str = ""
    observacoes: str = ""
    unidade_codigo: str = "videira"
    valido_ate: Optional[str] = None
    ator_uuid: Optional[str] = None


class PedidoSuspensao(BaseModel):
    suspenso_ate: Optional[str] = None
    ator_uuid: Optional[str] = None


def validar_placa(placa):
    placa = placa.upper().replace("-", "").replace(" ", "")
    if PLACA_ANTIGA.match(placa) or PLACA_MERCOSUL.match(placa):
        return placa
    return None


def consultar_titular(titular_uuid):
    try:
        resposta = httpx.get(f"{IDENTITY}/identity/usuarios/{titular_uuid}", timeout=TEMPOS)
        if resposta.status_code == 200:
            return resposta.json()
    except httpx.HTTPError:
        pass
    return None


def registrar_historico(conexao, veiculo_uuid, placa, acao, ator_uuid, detalhes):
    conexao.execute(
        "INSERT INTO veiculos_historico "
        "(veiculo_uuid, placa, acao, ator_uuid, detalhes, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
        (veiculo_uuid, placa, acao, ator_uuid, detalhes, eventos.agora_iso()),
    )


def publicar(conexao, topico, tipo, veiculo, titular, correlacao_id=None):
    evento = eventos.montar_evento(
        tipo,
        {
            "veiculo_uuid": veiculo["uuid"],
            "placa": veiculo["placa"],
            "titular_uuid": veiculo["titular_uuid"],
            "titular_nome": (titular or {}).get("nome"),
            "titular_perfil": (titular or {}).get("perfil"),
            "titular_cargo": (titular or {}).get("cargo"),
            "titular_matricula": (titular or {}).get("matricula"),
            "unidade_codigo": veiculo["unidade_codigo"],
            "status": veiculo["status"],
            "suspenso_ate": veiculo.get("suspenso_ate"),
            "valido_ate": veiculo.get("valido_ate"),
            "modelo": veiculo.get("modelo"),
            "cor": veiculo.get("cor"),
            "ativo": veiculo.get("ativo", 1),
        },
        versao=veiculo["versao"],
        correlacao_id=correlacao_id,
    )
    eventos.gravar_na_outbox(conexao, topico, evento)
    return evento


@app.post("/vehicle/veiculos", status_code=201, summary="Cadastrar veículo")
def cadastrar(pedido: PedidoVeiculo):
    placa = validar_placa(pedido.placa)
    if not placa:
        raise HTTPException(
            status_code=400,
            detail=f"Formato inválido '{pedido.placa}'. Use ABC1234 ou ABC1D23.",
        )

    titular = consultar_titular(pedido.titular_uuid)
    if not titular:
        raise HTTPException(status_code=400, detail="Titular não encontrado no Identity Service")

    conexao = conectar(BANCO)
    if conexao.execute("SELECT 1 FROM veiculos WHERE placa = ?", (placa,)).fetchone():
        conexao.close()
        raise HTTPException(status_code=409, detail=f"Placa {placa} já cadastrada")

    agora = eventos.agora_iso()
    veiculo = {
        "uuid": eventos.novo_id(),
        "placa": placa,
        "titular_uuid": pedido.titular_uuid,
        "modelo": pedido.modelo,
        "cor": pedido.cor,
        "observacoes": pedido.observacoes,
        "unidade_codigo": pedido.unidade_codigo,
        "status": "ativo",
        "suspenso_ate": None,
        "valido_ate": pedido.valido_ate,
        "ativo": 1,
        "versao": 1,
    }

    try:
        conexao.execute(
            "INSERT INTO veiculos (uuid, placa, titular_uuid, modelo, cor, observacoes, "
            "unidade_codigo, status, valido_ate, ativo, versao, criado_em, atualizado_em) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'ativo', ?, 1, 1, ?, ?)",
            (
                veiculo["uuid"], placa, pedido.titular_uuid, pedido.modelo, pedido.cor,
                pedido.observacoes, pedido.unidade_codigo, pedido.valido_ate, agora, agora,
            ),
        )
        registrar_historico(
            conexao, veiculo["uuid"], placa, "criado", pedido.ator_uuid,
            f"Veículo cadastrado para {titular['nome']}",
        )
        publicar(conexao, eventos.TOPICO_VEICULO_CADASTRADO, "vehicle.cadastrado", veiculo, titular)
        conexao.commit()
    finally:
        conexao.close()

    return {**veiculo, "titular_nome": titular["nome"], "titular_perfil": titular["perfil"]}


@app.get("/vehicle/veiculos", summary="Listar veículos")
def listar(titular_uuid: str = None):
    conexao = conectar(BANCO)
    if titular_uuid:
        linhas = conexao.execute(
            "SELECT * FROM veiculos WHERE ativo = 1 AND titular_uuid = ? ORDER BY placa",
            (titular_uuid,),
        ).fetchall()
    else:
        linhas = conexao.execute(
            "SELECT * FROM veiculos WHERE ativo = 1 ORDER BY placa"
        ).fetchall()
    conexao.close()
    return [dict(linha) for linha in linhas]


@app.get("/vehicle/veiculos/{placa}", summary="Consultar veículo por placa")
def obter(placa: str):
    conexao = conectar(BANCO)
    linha = conexao.execute(
        "SELECT * FROM veiculos WHERE placa = ? AND ativo = 1", (placa.upper(),)
    ).fetchone()
    conexao.close()
    if not linha:
        raise HTTPException(status_code=404, detail="Veículo não encontrado")
    return dict(linha)


@app.get("/vehicle/veiculos/{placa}/historico", summary="Histórico de um veículo")
def historico(placa: str):
    conexao = conectar(BANCO)
    linhas = conexao.execute(
        "SELECT * FROM veiculos_historico WHERE placa = ? ORDER BY timestamp DESC",
        (placa.upper(),),
    ).fetchall()
    conexao.close()
    return [dict(linha) for linha in linhas]


def _alterar(placa, acao, mutacao, topico, tipo, detalhes, ator_uuid):
    conexao = conectar(BANCO)
    linha = conexao.execute(
        "SELECT * FROM veiculos WHERE placa = ? AND ativo = 1", (placa.upper(),)
    ).fetchone()
    if not linha:
        conexao.close()
        raise HTTPException(status_code=404, detail="Veículo não encontrado")

    veiculo = dict(linha)
    veiculo.update(mutacao)
    veiculo["versao"] = linha["versao"] + 1

    try:
        conexao.execute(
            "UPDATE veiculos SET status = ?, suspenso_ate = ?, ativo = ?, versao = ?, "
            "atualizado_em = ? WHERE uuid = ?",
            (
                veiculo["status"], veiculo.get("suspenso_ate"), veiculo["ativo"],
                veiculo["versao"], eventos.agora_iso(), veiculo["uuid"],
            ),
        )
        registrar_historico(conexao, veiculo["uuid"], veiculo["placa"], acao, ator_uuid, detalhes)
        titular = consultar_titular(veiculo["titular_uuid"])
        publicar(conexao, topico, tipo, veiculo, titular)
        conexao.commit()
    finally:
        conexao.close()

    return {"ok": True, "placa": veiculo["placa"], "versao": veiculo["versao"]}


@app.post("/vehicle/veiculos/{placa}/suspensao", summary="Suspender acesso")
def suspender(placa: str, pedido: PedidoSuspensao):
    detalhe = (
        f"Suspenso até {pedido.suspenso_ate}" if pedido.suspenso_ate
        else "Suspenso administrativamente"
    )
    return _alterar(
        placa, "suspenso",
        {"status": "suspenso", "suspenso_ate": pedido.suspenso_ate, "ativo": 1},
        eventos.TOPICO_VEICULO_SUSPENSO, "vehicle.suspenso", detalhe, pedido.ator_uuid,
    )


@app.post("/vehicle/veiculos/{placa}/reativacao", summary="Reativar acesso")
def reativar(placa: str, pedido: PedidoSuspensao):
    return _alterar(
        placa, "reativado",
        {"status": "ativo", "suspenso_ate": None, "ativo": 1},
        eventos.TOPICO_VEICULO_ALTERADO, "vehicle.alterado",
        "Acesso reativado", pedido.ator_uuid,
    )


@app.delete("/vehicle/veiculos/{placa}", summary="Remover veículo")
def remover(placa: str, ator_uuid: str = None):
    return _alterar(
        placa, "removido",
        {"status": "removido", "ativo": 0},
        eventos.TOPICO_VEICULO_REMOVIDO, "vehicle.removido",
        "Veículo removido do cadastro", ator_uuid,
    )


@app.get("/vehicle/outbox", summary="Estado da outbox (diagnóstico)")
def estado_outbox():
    conexao = conectar(BANCO)
    pendentes = conexao.execute(
        "SELECT COUNT(*) AS n FROM outbox WHERE publicado_em IS NULL"
    ).fetchone()["n"]
    publicados = conexao.execute(
        "SELECT COUNT(*) AS n FROM outbox WHERE publicado_em IS NOT NULL"
    ).fetchone()["n"]
    conexao.close()
    return {"pendentes": pendentes, "publicados": publicados}


@app.get("/health")
def saude():
    return {
        "status": "ok",
        "servico": "vehicle-service",
        "banco": os.path.basename(BANCO),
        "broker": cliente_mqtt.conectado,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8002, log_level="warning")
