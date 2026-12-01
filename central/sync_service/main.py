import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from fastapi import FastAPI

from comum import eventos
from comum.banco import caminho, conectar

BANCO = caminho("sync.db")
UNIDADE = os.environ.get("UNIDADE", "videira")

app = FastAPI(
    title="Sync Service",
    description="Controla versões e a convergência entre a plataforma central e as unidades.",
    version="2.0",
)

cliente_mqtt = eventos.ClienteMQTT("sync-service").iniciar()
consumidor = eventos.ConsumidorIdempotente(BANCO)


def criar_esquema():
    conexao = conectar(BANCO)
    conexao.executescript(
        f"""
        CREATE TABLE IF NOT EXISTS sync_control (
            unidade_codigo TEXT PRIMARY KEY,
            versao_local   INTEGER NOT NULL DEFAULT 0,
            versao_servidor INTEGER NOT NULL DEFAULT 0,
            ultima_sync    TEXT,
            status         TEXT NOT NULL DEFAULT 'sincronizado'
        );

        {eventos.SQL_EVENTOS_PROCESSADOS};

        INSERT OR IGNORE INTO sync_control (unidade_codigo, versao_local, versao_servidor,
                                            ultima_sync, status)
        VALUES ('{UNIDADE}', 0, 0, NULL, 'sincronizado');
        """
    )
    conexao.commit()
    conexao.close()


criar_esquema()


def incrementar(conexao, coluna):
    conexao.execute(
        f"UPDATE sync_control SET {coluna} = {coluna} + 1, ultima_sync = ? "
        f"WHERE unidade_codigo = ?",
        (eventos.agora_iso(), UNIDADE),
    )
    linha = conexao.execute(
        "SELECT versao_local, versao_servidor FROM sync_control WHERE unidade_codigo = ?",
        (UNIDADE,),
    ).fetchone()
    status = "sincronizado" if linha["versao_local"] == linha["versao_servidor"] else "pendente"
    conexao.execute(
        "UPDATE sync_control SET status = ? WHERE unidade_codigo = ?", (status, UNIDADE)
    )


def ao_receber_evento_veiculo(evento):
    consumidor.processar(evento, lambda conexao, ev: incrementar(conexao, "versao_servidor"))


def ao_receber_decisao(evento):
    consumidor.processar(evento, lambda conexao, ev: incrementar(conexao, "versao_local"))


for topico in (
    eventos.TOPICO_VEICULO_CADASTRADO,
    eventos.TOPICO_VEICULO_ALTERADO,
    eventos.TOPICO_VEICULO_SUSPENSO,
    eventos.TOPICO_VEICULO_REMOVIDO,
):
    cliente_mqtt.assinar(topico, ao_receber_evento_veiculo)

cliente_mqtt.assinar(eventos.TOPICO_DECISAO, ao_receber_decisao)


@app.get("/sync/estado/{unidade}", summary="Estado de sincronização da unidade")
def estado(unidade: str):
    conexao = conectar(BANCO)
    linha = conexao.execute(
        "SELECT * FROM sync_control WHERE unidade_codigo = ?", (unidade,)
    ).fetchone()
    conexao.close()
    if not linha:
        return {
            "unidade_codigo": unidade,
            "versao_local": 0,
            "versao_servidor": 0,
            "ultima_sync": None,
            "status": "desconhecido",
        }
    return dict(linha)


@app.get("/health")
def saude():
    return {
        "status": "ok",
        "servico": "sync-service",
        "banco": os.path.basename(BANCO),
        "broker": cliente_mqtt.conectado,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8005, log_level="warning")
