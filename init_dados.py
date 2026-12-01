import datetime
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx

from comum import eventos, seguranca
from comum.banco import caminho, conectar

VEHICLE = os.environ.get("VEHICLE_URL", "http://127.0.0.1:8002")
IDENTITY = os.environ.get("IDENTITY_URL", "http://127.0.0.1:8001")
MOVEMENT = os.environ.get("MOVEMENT_URL", "http://127.0.0.1:8007")
AUTHZ = os.environ.get("AUTHZ_URL", "http://127.0.0.1:8003")
EDGE = os.environ.get("EDGE_URL", "http://127.0.0.1:8006")

FAIXAS = [
    ("entrada-01", "Entrada 01", "ENTRADA"),
    ("saida-01", "Saída 01", "SAIDA"),
]

USUARIOS = [
    ("0000001", "Administrador SouIFC", "administrador", "TI", "videira"),
    ("2021001", "João Silva", "servidor", "Professor", "videira"),
    ("2021002", "Maria Santos", "servidor", "Funcionária", "videira"),
    ("2021003", "Carlos Lima", "aluno", None, "videira"),
    ("2021004", "Fernanda Costa", "servidor", "Funcionária", "videira"),
    ("2021005", "Dr. Carlos Oliveira", "servidor", "Professor", "videira"),
    ("2021006", "Ana Paula Martins", "servidor", "Funcionária", "videira"),
    ("2021007", "Pedro Henrique Ramos", "aluno", None, "videira"),
    ("2021008", "Ana Costa", "visitante", None, "videira"),
    ("2021009", "Paulo Menezes", "administrador", "Reitor", "todas"),
    ("2021010", "Prestador de Serviço", "visitante", None, "videira"),
    ("3000001", "Vigilante da Guarita", "vigilante", "Vigilante", "videira"),
]

VEICULOS = [
    ("2021001", "ABC1234", "Honda Civic", "Preto", None, "videira", None),
    ("2021002", "DEF5678", "Toyota Corolla", "Branco", None, "videira", None),
    ("2021003", "GHI9012", "VW Gol", "Cinza", None, "videira", None),
    ("2021004", "JKL3456", "Hyundai HB20", "Vermelho", None, "videira", None),
    ("2021005", "YEM6256", "Honda City", "Prata", None, "videira", None),
    ("2021006", "TBA5664", "Fiat Cronos", "Branco", None, "videira", None),
    ("2021007", "YHP7075", "Chevrolet Onix", "Azul", None, "videira", None),
    ("2021008", "ABC1D23", "Fiat Argo", "Preto", "Visitante: evento institucional",
     "videira", None),
    ("2021009", "IFC2A25", "Jeep Compass", "Preto", "Veículo oficial: Reitoria",
     "todas", None),
    ("2021010", "TMP9999", "Renault Kwid", "Branco", "Prestador: acesso temporário",
     "videira", (datetime.datetime.now() + datetime.timedelta(days=30)).isoformat(
         timespec="seconds")),
    ("2021006", "PUX4429", "Ford Ka", "Prata", None, "videira", None),
]


def esperar_servico(url, nome, tentativas=30):
    for _ in range(tentativas):
        try:
            if httpx.get(f"{url}/health", timeout=1.5).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(1)
    print(f"  [!] {nome} não respondeu em {tentativas}s")
    return False


def criar_usuarios():
    banco = caminho("identity.db")
    conexao = conectar(banco)
    agora = datetime.datetime.now().isoformat(timespec="seconds")

    mapa = {}
    for matricula, nome, perfil, cargo, unidade in USUARIOS:
        linha = conexao.execute(
            "SELECT uuid FROM usuarios WHERE matricula = ?", (matricula,)
        ).fetchone()
        if linha:
            mapa[matricula] = linha["uuid"]
            continue

        uuid_usuario = eventos.novo_id()
        senha = seguranca.hash_senha("123456")
        conexao.execute(
            "INSERT INTO usuarios (uuid, matricula, senha_hash, nome, perfil, cargo, "
            "unidade_codigo, ativo, criado_em) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)",
            (uuid_usuario, matricula, senha, nome, perfil, cargo, unidade, agora),
        )
        mapa[matricula] = uuid_usuario

    conexao.commit()
    conexao.close()
    print(f"  [identity.db] {len(mapa)} usuários")
    return mapa


def criar_veiculos(mapa_usuarios):
    criados = 0
    for matricula, placa, modelo, cor, obs, unidade, validade in VEICULOS:
        titular_uuid = mapa_usuarios.get(matricula)
        if not titular_uuid:
            continue
        try:
            resposta = httpx.post(
                f"{VEHICLE}/vehicle/veiculos",
                json={
                    "placa": placa,
                    "titular_uuid": titular_uuid,
                    "modelo": modelo,
                    "cor": cor,
                    "observacoes": obs or "",
                    "unidade_codigo": unidade,
                    "valido_ate": validade,
                },
                timeout=5.0,
            )
            if resposta.status_code == 201:
                criados += 1
            elif resposta.status_code != 409:
                print(f"  [!] {placa}: {resposta.text[:90]}")
        except httpx.HTTPError as erro:
            print(f"  [!] {placa}: {erro}")

    print(f"  [vehicle.db] {criados} veículos cadastrados via interface")


def criar_faixas():
    if not esperar_servico(MOVEMENT, "Movement Service"):
        print("  [!] faixas não criadas: o movement-service precisa do MySQL "
              "(docker compose up -d mysql)")
        return
    for _ in range(30):
        try:
            if httpx.get(f"{MOVEMENT}/health", timeout=1.5).json().get("banco_ok"):
                break
        except httpx.HTTPError:
            pass
        time.sleep(1)

    sessao = httpx.post(f"{IDENTITY}/identity/sessoes",
                        json={"matricula": "0000001", "senha": "123456"}, timeout=5.0)
    token = sessao.json()["access_token"]
    criadas = 0
    for codigo, nome, sentido in FAIXAS:
        resposta = httpx.post(
            f"{MOVEMENT}/movement/faixas",
            json={"codigo": codigo, "nome": nome, "sentido": sentido},
            headers={"Authorization": f"Bearer {token}"}, timeout=5.0,
        )
        if resposta.status_code == 201:
            criadas += 1
        elif resposta.status_code != 409:
            print(f"  [!] faixa {codigo}: {resposta.text[:90]}")
    print(f"  [mysql:souifc_movement] faixas {', '.join(n for _, n, _ in FAIXAS)} "
          f"({criadas} nova(s), {len(FAIXAS) - criadas} já existente(s))")


def conferir_replicacao():
    print("\n  Aguardando propagação dos eventos...")
    time.sleep(4)

    for nome, url, campo in (
        ("Authorization", f"{AUTHZ}/authz/replica", "veiculos_na_replica"),
        ("Edge Agent", f"{EDGE}/edge/estado", "veiculos_na_replica"),
    ):
        try:
            total = httpx.get(url, timeout=3.0).json()[campo]
            marca = "ok" if total > 0 else "VAZIA"
            print(f"  [{nome}] réplica: {total} veículos [{marca}]")
        except (httpx.HTTPError, KeyError, ValueError) as erro:
            print(f"  [{nome}] não foi possível consultar: {erro}")


def main():
    print("=" * 62)
    print("  Carga inicial: Plataforma SouIFC")
    print("=" * 62)

    if not esperar_servico(VEHICLE, "Vehicle Service"):
        print("\n  Suba os serviços antes: python run_all.py")
        return 1

    mapa = criar_usuarios()
    criar_veiculos(mapa)
    criar_faixas()
    conferir_replicacao()

    print("\n" + "=" * 62)
    print("  Pronto. Portal: http://localhost:8080")
    print("  Login administrador: 0000001 / 123456")
    print("  Login vigilante:     3000001 / 123456")
    print("  Login aluno:         2021003 / 123456")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(main())
