import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import datetime

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from comum import seguranca
from comum.banco import caminho, conectar

BANCO = caminho("identity.db")

app = FastAPI(
    title="Identity Service",
    description="Autentica pessoas, emite credenciais e informa vínculo institucional.",
    version="2.0",
)


def criar_esquema():
    conexao = conectar(BANCO)
    conexao.executescript(
        """
        CREATE TABLE IF NOT EXISTS usuarios (
            uuid           TEXT PRIMARY KEY,
            matricula      TEXT UNIQUE NOT NULL,
            senha_hash     TEXT NOT NULL,
            nome           TEXT NOT NULL,
            perfil         TEXT NOT NULL,
            cargo          TEXT,
            unidade_codigo TEXT NOT NULL DEFAULT 'videira',
            ativo          INTEGER NOT NULL DEFAULT 1,
            criado_em      TEXT NOT NULL
        );

        -- FK INTERNA: usuarios e refresh_tokens pertencem AO MESMO serviço.
        -- Chave estrangeira só é permitida dentro da fronteira do serviço.
        CREATE TABLE IF NOT EXISTS refresh_tokens (
            token        TEXT PRIMARY KEY,
            usuario_uuid TEXT NOT NULL REFERENCES usuarios(uuid) ON DELETE CASCADE,
            expira_em    TEXT NOT NULL,
            criado_em    TEXT NOT NULL
        );
        """
    )
    conexao.commit()
    conexao.close()


criar_esquema()


class PedidoSessao(BaseModel):
    matricula: str
    senha: str


class PedidoRenovacao(BaseModel):
    refresh_token: str


def autenticar(matricula, senha):
    conexao = conectar(BANCO)
    linha = conexao.execute(
        "SELECT * FROM usuarios WHERE matricula = ? AND ativo = 1", (matricula,)
    ).fetchone()
    conexao.close()

    if not linha or not seguranca.verificar_senha(senha, linha["senha_hash"]):
        return None
    return dict(linha)


@app.post("/identity/sessoes", summary="Autenticar e emitir credenciais")
def criar_sessao(pedido: PedidoSessao):
    usuario = autenticar(pedido.matricula, pedido.senha)
    if not usuario:
        raise HTTPException(status_code=401, detail="Matrícula ou senha inválidos")

    token = seguranca.gerar_jwt(
        {
            "sub": usuario["uuid"],
            "matricula": usuario["matricula"],
            "nome": usuario["nome"],
            "perfil": usuario["perfil"],
            "unidade": usuario["unidade_codigo"],
        }
    )
    refresh = seguranca.gerar_token_renovacao()

    conexao = conectar(BANCO)
    conexao.execute(
        "INSERT INTO refresh_tokens (token, usuario_uuid, expira_em, criado_em) "
        "VALUES (?, ?, ?, ?)",
        (
            refresh,
            usuario["uuid"],
            seguranca.expiracao_token_renovacao(),
            datetime.datetime.now().isoformat(timespec="seconds"),
        ),
    )
    conexao.commit()
    conexao.close()

    return {
        "access_token": token,
        "refresh_token": refresh,
        "token_type": "bearer",
        "usuario": {
            "uuid": usuario["uuid"],
            "matricula": usuario["matricula"],
            "nome": usuario["nome"],
            "perfil": usuario["perfil"],
            "cargo": usuario["cargo"],
            "unidade_codigo": usuario["unidade_codigo"],
        },
    }


@app.post("/identity/sessoes/renovacao", summary="Renovar credencial de acesso")
def renovar_sessao(pedido: PedidoRenovacao):
    conexao = conectar(BANCO)
    linha = conexao.execute(
        "SELECT r.*, u.matricula, u.nome, u.perfil, u.unidade_codigo "
        "FROM refresh_tokens r JOIN usuarios u ON u.uuid = r.usuario_uuid "
        "WHERE r.token = ?",
        (pedido.refresh_token,),
    ).fetchone()
    conexao.close()

    if not linha:
        raise HTTPException(status_code=401, detail="Token de renovação inválido")
    if datetime.datetime.now() > datetime.datetime.fromisoformat(linha["expira_em"]):
        raise HTTPException(status_code=401, detail="Token de renovação expirado")

    token = seguranca.gerar_jwt(
        {
            "sub": linha["usuario_uuid"],
            "matricula": linha["matricula"],
            "nome": linha["nome"],
            "perfil": linha["perfil"],
            "unidade": linha["unidade_codigo"],
        }
    )
    return {"access_token": token, "token_type": "bearer"}


@app.post("/identity/sessoes/encerramento", summary="Revogar token de renovação")
def encerrar_sessao(pedido: PedidoRenovacao):
    conexao = conectar(BANCO)
    conexao.execute("DELETE FROM refresh_tokens WHERE token = ?", (pedido.refresh_token,))
    conexao.commit()
    conexao.close()
    return {"ok": True}


@app.get("/identity/usuarios/{uuid_usuario}", summary="Dados públicos de um titular")
def obter_usuario(uuid_usuario: str):
    conexao = conectar(BANCO)
    linha = conexao.execute(
        "SELECT uuid, matricula, nome, perfil, cargo, unidade_codigo, ativo "
        "FROM usuarios WHERE uuid = ?",
        (uuid_usuario,),
    ).fetchone()
    conexao.close()

    if not linha:
        raise HTTPException(status_code=404, detail="Usuário não encontrado")
    return dict(linha)


@app.get("/identity/usuarios", summary="Listar titulares")
def listar_usuarios(matricula: str = None):
    conexao = conectar(BANCO)
    if matricula:
        linhas = conexao.execute(
            "SELECT uuid, matricula, nome, perfil, cargo, unidade_codigo, ativo "
            "FROM usuarios WHERE matricula = ?",
            (matricula,),
        ).fetchall()
    else:
        linhas = conexao.execute(
            "SELECT uuid, matricula, nome, perfil, cargo, unidade_codigo, ativo "
            "FROM usuarios WHERE ativo = 1 ORDER BY nome"
        ).fetchall()
    conexao.close()
    return [dict(linha) for linha in linhas]


@app.get("/health")
def saude():
    return {"status": "ok", "servico": "identity-service", "banco": os.path.basename(BANCO)}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8001, log_level="warning")
