import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import threading
import time

import httpx

from comum import eventos
from comum.banco import caminho, conectar
from comum.regras import avaliar_acesso
from disjuntor import Disjuntor

BANCO = caminho("edge_cache.db")
AUTHZ = os.environ.get("AUTHZ_URL", "http://127.0.0.1:8003")
UNIDADE = os.environ.get("UNIDADE", "videira")
TEMPO_LIMITE = float(os.environ.get("TEMPO_LIMITE", "2.0"))

TEMPO_LIMITE_CONEXAO = float(os.environ.get("TEMPO_LIMITE_CONEXAO", "0.5"))

TEMPOS = httpx.Timeout(TEMPO_LIMITE, connect=TEMPO_LIMITE_CONEXAO)

cliente_mqtt = eventos.ClienteMQTT("edge-agent").iniciar()
consumidor = eventos.ConsumidorIdempotente(BANCO)
disjuntor = Disjuntor(limiar_falhas=3, recuperacao_segundos=15.0)


def criar_esquema():
    conexao = conectar(BANCO)
    conexao.executescript(
        f"""
        CREATE TABLE IF NOT EXISTS veiculos_replica (
            veiculo_uuid      TEXT PRIMARY KEY,
            placa             TEXT UNIQUE NOT NULL,
            titular_uuid      TEXT,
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

        CREATE TABLE IF NOT EXISTS unidade_replica (
            codigo             TEXT PRIMARY KEY,
            nome               TEXT,
            horario_abertura   TEXT NOT NULL DEFAULT '06:00',
            horario_fechamento TEXT NOT NULL DEFAULT '22:00',
            restricao_horario  INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS decisoes_pendentes (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            placa         TEXT NOT NULL,
            autorizado    INTEGER NOT NULL,
            motivo        TEXT,
            modo          TEXT,
            confianca     TEXT,
            titular_nome  TEXT,
            correlacao_id TEXT,
            timestamp     TEXT NOT NULL,
            enviado_em    TEXT
        );

        {eventos.SQL_EVENTOS_PROCESSADOS};

        INSERT OR IGNORE INTO unidade_replica (codigo, nome) VALUES ('{UNIDADE}', 'Campus');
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
            placa=excluded.placa, titular_nome=excluded.titular_nome,
            titular_perfil=excluded.titular_perfil, titular_cargo=excluded.titular_cargo,
            titular_matricula=excluded.titular_matricula,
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
    print(f"[edge] réplica local: {d['placa']} v{evento['versao']} ({evento['tipo']})")


def aplicar_politica(conexao, evento):
    d = evento["dados"]
    conexao.execute(
        "INSERT INTO unidade_replica (codigo, horario_abertura, horario_fechamento, "
        "restricao_horario) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(codigo) DO UPDATE SET horario_abertura=excluded.horario_abertura, "
        "horario_fechamento=excluded.horario_fechamento, "
        "restricao_horario=excluded.restricao_horario",
        (d["codigo"], d["horario_abertura"], d["horario_fechamento"], d["restricao_horario"]),
    )
    print(f"[edge] política replicada: restrição {'ativa' if d['restricao_horario'] else 'inativa'}")


def carregar_local(placa):
    conexao = conectar(BANCO)
    veiculo = conexao.execute(
        "SELECT * FROM veiculos_replica WHERE placa = ?", (placa.upper(),)
    ).fetchone()
    unidade = conexao.execute(
        "SELECT * FROM unidade_replica WHERE codigo = ?", (UNIDADE,)
    ).fetchone()
    conexao.close()
    return (dict(veiculo) if veiculo else None, dict(unidade) if unidade else None)


def decidir_online(placa, correlacao_id, confianca):
    try:
        resposta = httpx.get(
            f"{AUTHZ}/authz/decisoes",
            params={
                "placa": placa,
                "unidade": UNIDADE,
                "correlacao_id": correlacao_id,
                "confianca": confianca,
            },
            timeout=TEMPOS,
        )
        if resposta.status_code == 200:
            return resposta.json()
    except httpx.HTTPError:
        pass
    return None


def decidir_offline(placa):
    veiculo, unidade = carregar_local(placa)
    decisao = avaliar_acesso(veiculo, unidade, UNIDADE)
    decisao["placa"] = placa.upper()
    decisao["modo"] = "OFFLINE"
    return decisao


def enfileirar_decisao(decisao, confianca):
    conexao = conectar(BANCO)
    conexao.execute(
        "INSERT INTO decisoes_pendentes (placa, autorizado, motivo, modo, confianca, "
        "titular_nome, correlacao_id, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            decisao["placa"], 1 if decisao["autorizado"] else 0, decisao["motivo"],
            decisao["modo"], confianca, decisao.get("titular"),
            decisao.get("correlacao_id"), eventos.agora_iso(),
        ),
    )
    conexao.commit()
    conexao.close()


def processar_placa(evento):
    inicio = time.time()
    placa = (evento.get("placa") or evento.get("dados", {}).get("placa", "")).upper().strip()
    if not placa:
        return

    correlacao_id = evento.get("correlacao_id") or eventos.novo_id()
    confianca = evento.get("confianca") or evento.get("dados", {}).get("confianca")

    decisao = None
    if disjuntor.permite_tentativa():
        decisao = decidir_online(placa, correlacao_id, confianca)
        if decisao:
            disjuntor.registrar_sucesso()
        else:
            disjuntor.registrar_falha()
    else:
        print(f"[edge] disjuntor ABERTO: consulta não tentada para {placa}")

    if decisao is None:
        decisao = decidir_offline(placa)
        decisao["correlacao_id"] = correlacao_id
        enfileirar_decisao(decisao, confianca)

    decisao.setdefault("correlacao_id", correlacao_id)
    latencia_ms = round((time.time() - inicio) * 1000, 1)

    comando = {
        "placa": decisao["placa"],
        "decisao": "conceder" if decisao["autorizado"] else "negar",
        "acao": "ABRIR" if decisao["autorizado"] else "MANTER_FECHADO",
        "motivo": decisao["motivo"],
        "modo": decisao["modo"],
        "titular": decisao.get("titular"),
        "perfil": decisao.get("perfil"),
        "cargo": decisao.get("cargo"),
        "matricula": decisao.get("matricula"),
        "confianca": confianca,
        "latencia_ms": latencia_ms,
        "correlacao_id": decisao["correlacao_id"],
        "ocorrido_em": eventos.agora_iso(),
    }
    cliente_mqtt.publicar(eventos.TOPICO_CANCELA, comando, reter=False)

    simbolo = "AUTORIZADO" if decisao["autorizado"] else "NEGADO"
    print(
        f"[edge] {placa}: {simbolo} [{decisao['modo']}] {decisao['motivo']} "
        f"({latencia_ms} ms, corr {decisao['correlacao_id'][:8]})"
    )


def drenar_pendentes():
    while True:
        time.sleep(5)
        if not disjuntor.permite_tentativa():
            continue
        try:
            conexao = conectar(BANCO)
            pendentes = conexao.execute(
                "SELECT * FROM decisoes_pendentes WHERE enviado_em IS NULL "
                "ORDER BY id LIMIT 50"
            ).fetchall()
            if not pendentes:
                conexao.close()
                continue

            for linha in pendentes:
                try:
                    resposta = httpx.post(
                        f"{AUTHZ}/authz/decisoes/registro",
                        json={
                            "placa": linha["placa"],
                            "autorizado": bool(linha["autorizado"]),
                            "motivo": linha["motivo"],
                            "modo": linha["modo"],
                            "confianca": linha["confianca"],
                            "titular_nome": linha["titular_nome"],
                            "correlacao_id": linha["correlacao_id"],
                        },
                        timeout=TEMPOS,
                    )
                    if resposta.status_code == 200:
                        conexao.execute(
                            "UPDATE decisoes_pendentes SET enviado_em = ? WHERE id = ?",
                            (eventos.agora_iso(), linha["id"]),
                        )
                except httpx.HTTPError:
                    break
            conexao.commit()
            conexao.close()
        except Exception as erro:
            print(f"[edge] falha ao drenar pendentes: {erro}")


cliente_mqtt.assinar(eventos.TOPICO_PERCEPCAO, processar_placa)

for topico in (
    eventos.TOPICO_VEICULO_CADASTRADO,
    eventos.TOPICO_VEICULO_ALTERADO,
    eventos.TOPICO_VEICULO_SUSPENSO,
    eventos.TOPICO_VEICULO_REMOVIDO,
):
    cliente_mqtt.assinar(
        topico, lambda ev: consumidor.processar(ev, aplicar_na_replica, versao_na_replica)
    )

cliente_mqtt.assinar(
    eventos.TOPICO_POLITICA, lambda ev: consumidor.processar(ev, aplicar_politica)
)


def estado():
    conexao = conectar(BANCO)
    replica = conexao.execute("SELECT COUNT(*) AS n FROM veiculos_replica").fetchone()["n"]
    pendentes = conexao.execute(
        "SELECT COUNT(*) AS n FROM decisoes_pendentes WHERE enviado_em IS NULL"
    ).fetchone()["n"]
    conexao.close()
    return {
        "unidade": UNIDADE,
        "veiculos_na_replica": replica,
        "decisoes_pendentes": pendentes,
        "disjuntor": disjuntor.instantaneo(),
        "broker": cliente_mqtt.conectado,
    }


def main():
    print("=" * 62)
    print(f"  Edge Agent: unidade {UNIDADE}")
    print(f"  Banco local: {BANCO}")
    print(f"  Authorization Service: {AUTHZ} (tempo limite {TEMPO_LIMITE}s)")
    print(f"  Assinando: {eventos.TOPICO_PERCEPCAO}")
    print("=" * 62)

    threading.Thread(target=drenar_pendentes, daemon=True).start()

    from fastapi import FastAPI
    import uvicorn

    api = FastAPI(title="Edge Agent", version="2.0")

    @api.get("/health")
    def saude():
        return {"status": "ok", "servico": "edge-agent", **estado()}

    @api.get("/edge/estado")
    def ver_estado():
        return estado()

    uvicorn.run(api, host="0.0.0.0", port=8006, log_level="warning")


if __name__ == "__main__":
    main()
