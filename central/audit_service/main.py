import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import json

from fastapi import FastAPI
from typing import Optional

from pydantic import BaseModel

from comum import eventos
from comum.banco import caminho, conectar

BANCO = caminho("audit.db")

app = FastAPI(
    title="Audit Log Service",
    description="Registra eventos administrativos e decisões de acesso, em regime imutável.",
    version="2.0",
)

cliente_mqtt = eventos.ClienteMQTT("audit-service").iniciar()
consumidor = eventos.ConsumidorIdempotente(BANCO)


def criar_esquema():
    conexao = conectar(BANCO)
    conexao.executescript(
        f"""
        CREATE TABLE IF NOT EXISTS audit_log (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            tipo          TEXT NOT NULL,
            ator_uuid     TEXT,                   -- OPACO
            ator_descricao TEXT,
            detalhes      TEXT,
            correlacao_id TEXT,
            timestamp     TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_audit_correlacao ON audit_log(correlacao_id);

        {eventos.SQL_EVENTOS_PROCESSADOS};
        """
    )
    conexao.commit()
    conexao.close()


criar_esquema()


class PedidoRegistro(BaseModel):
    tipo: str
    ator_uuid: Optional[str] = None
    ator_descricao: Optional[str] = None
    detalhes: Optional[str] = None
    correlacao_id: Optional[str] = None


def gravar(conexao, tipo, ator_uuid, ator_descricao, detalhes, correlacao_id):
    conexao.execute(
        "INSERT INTO audit_log (tipo, ator_uuid, ator_descricao, detalhes, correlacao_id, "
        "timestamp) VALUES (?, ?, ?, ?, ?, ?)",
        (tipo, ator_uuid, ator_descricao, detalhes, correlacao_id, eventos.agora_iso()),
    )


def ao_receber_evento(evento):
    def aplicar(conexao, ev):
        d = ev.get("dados", {})
        if ev["tipo"].startswith("vehicle."):
            acao = ev["tipo"].split(".", 1)[1]
            detalhes = f"Veículo {d.get('placa')}: {acao} (v{ev.get('versao')})"
        elif ev["tipo"] == "authz.decisao":
            resultado = "autorizado" if d.get("autorizado") else "negado"
            detalhes = (
                f"Acesso {resultado} para {d.get('placa')} "
                f"[{d.get('modo')}]: {d.get('motivo')}"
            )
        elif ev["tipo"] == "movement.entrada":
            detalhes = (
                f"Entrada de {d.get('placa')} pela {d.get('faixa_nome')} "
                f"[{d.get('modo')}, origem {d.get('origem')}]: permanência aberta"
            )
        elif ev["tipo"] == "movement.saida":
            detalhes = (
                f"Saída de {d.get('placa')} pela {d.get('faixa_nome')}: "
                f"permanência de {d.get('permanencia_min')} min encerrada"
            )
        elif ev["tipo"] == "movement.excecao":
            detalhes = f"Exceção {d.get('alerta')} para {d.get('placa')} na faixa {d.get('faixa')}"
        elif ev["tipo"] == "authz.politica":
            detalhes = (
                f"Política da unidade {d.get('codigo')}: "
                f"{d.get('horario_abertura')}–{d.get('horario_fechamento')}, "
                f"restrição {'ativa' if d.get('restricao_horario') else 'inativa'}"
            )
        else:
            detalhes = json.dumps(d, ensure_ascii=False)[:500]

        gravar(conexao, ev["tipo"], d.get("ator_uuid"), d.get("titular_nome"),
               detalhes, ev.get("correlacao_id"))

    consumidor.processar(evento, aplicar)


for topico in (
    eventos.TOPICO_VEICULO_CADASTRADO,
    eventos.TOPICO_VEICULO_ALTERADO,
    eventos.TOPICO_VEICULO_SUSPENSO,
    eventos.TOPICO_VEICULO_REMOVIDO,
    eventos.TOPICO_DECISAO,
    eventos.TOPICO_POLITICA,
    eventos.TOPICO_MOVIMENTO_ENTRADA,
    eventos.TOPICO_MOVIMENTO_SAIDA,
    eventos.TOPICO_MOVIMENTO_EXCECAO,
):
    cliente_mqtt.assinar(topico, ao_receber_evento)


@app.post("/audit/eventos", status_code=201, summary="Registrar evento auditável")
def registrar(pedido: PedidoRegistro):
    conexao = conectar(BANCO)
    gravar(conexao, pedido.tipo, pedido.ator_uuid, pedido.ator_descricao,
           pedido.detalhes, pedido.correlacao_id)
    conexao.commit()
    conexao.close()
    return {"ok": True}


@app.get("/audit/eventos", summary="Consultar trilha de auditoria")
def listar(limite: int = 200, correlacao_id: str = None):
    conexao = conectar(BANCO)
    if correlacao_id:
        linhas = conexao.execute(
            "SELECT * FROM audit_log WHERE correlacao_id = ? ORDER BY id",
            (correlacao_id,),
        ).fetchall()
    else:
        linhas = conexao.execute(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limite,)
        ).fetchall()
    conexao.close()
    return [dict(linha) for linha in linhas]


@app.get("/health")
def saude():
    return {
        "status": "ok",
        "servico": "audit-service",
        "banco": os.path.basename(BANCO),
        "broker": cliente_mqtt.conectado,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8004, log_level="warning")
