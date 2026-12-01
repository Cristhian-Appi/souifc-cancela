import os
import sqlite3

PASTA_DADOS = os.environ.get(
    "SOUIFC_DADOS",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dados"),
)


def caminho(nome_banco):
    os.makedirs(PASTA_DADOS, exist_ok=True)
    return os.path.join(PASTA_DADOS, nome_banco)


def conectar(caminho_banco):
    conexao = sqlite3.connect(caminho_banco, timeout=10)
    conexao.row_factory = sqlite3.Row
    conexao.execute("PRAGMA journal_mode=WAL")
    conexao.execute("PRAGMA foreign_keys=ON")
    return conexao


def linhas_para_dicts(linhas):
    return [dict(linha) for linha in linhas]
