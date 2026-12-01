import os

import httpx

IDENTITY = os.environ.get("IDENTITY_URL", "http://127.0.0.1:8001")
VEHICLE = os.environ.get("VEHICLE_URL", "http://127.0.0.1:8002")
AUTHZ = os.environ.get("AUTHZ_URL", "http://127.0.0.1:8003")
AUDIT = os.environ.get("AUDIT_URL", "http://127.0.0.1:8004")
SYNC = os.environ.get("SYNC_URL", "http://127.0.0.1:8005")
EDGE = os.environ.get("EDGE_URL", "http://127.0.0.1:8006")
MOVEMENT = os.environ.get("MOVEMENT_URL", "http://127.0.0.1:8007")

SERVICOS = {
    "identity": IDENTITY,
    "vehicle": VEHICLE,
    "authorization": AUTHZ,
    "audit": AUDIT,
    "sync": SYNC,
    "edge": EDGE,
    "movement": MOVEMENT,
}

TEMPO_LIMITE = 3.0
TEMPOS = httpx.Timeout(TEMPO_LIMITE, connect=0.5)


def _get(url, **params):
    try:
        resposta = httpx.get(url, params=params or None, timeout=TEMPOS)
        if resposta.status_code == 200:
            return resposta.json()
    except httpx.HTTPError:
        pass
    return None


def _post(url, dados=None):
    try:
        resposta = httpx.post(url, json=dados or {}, timeout=TEMPOS)
        return resposta.status_code < 400, resposta.json()
    except httpx.HTTPError as erro:
        return False, {"detail": f"Serviço indisponível: {erro}"}


def autenticar(matricula, senha):
    return _post(f"{IDENTITY}/identity/sessoes", {"matricula": matricula, "senha": senha})


def renovar(refresh_token):
    return _post(f"{IDENTITY}/identity/sessoes/renovacao", {"refresh_token": refresh_token})


def encerrar_sessao(refresh_token):
    return _post(f"{IDENTITY}/identity/sessoes/encerramento", {"refresh_token": refresh_token})


def obter_usuario(uuid_usuario):
    return _get(f"{IDENTITY}/identity/usuarios/{uuid_usuario}")


def listar_usuarios(matricula=None):
    return _get(f"{IDENTITY}/identity/usuarios", matricula=matricula) or []


def listar_veiculos(titular_uuid=None):
    return _get(f"{VEHICLE}/vehicle/veiculos", titular_uuid=titular_uuid) or []


def cadastrar_veiculo(dados):
    return _post(f"{VEHICLE}/vehicle/veiculos", dados)


def suspender_veiculo(placa, suspenso_ate, ator_uuid):
    return _post(
        f"{VEHICLE}/vehicle/veiculos/{placa}/suspensao",
        {"suspenso_ate": suspenso_ate, "ator_uuid": ator_uuid},
    )


def reativar_veiculo(placa, ator_uuid):
    return _post(
        f"{VEHICLE}/vehicle/veiculos/{placa}/reativacao", {"ator_uuid": ator_uuid}
    )


def remover_veiculo(placa, ator_uuid):
    try:
        resposta = httpx.delete(
            f"{VEHICLE}/vehicle/veiculos/{placa}",
            params={"ator_uuid": ator_uuid},
            timeout=TEMPOS,
        )
        return resposta.status_code < 400, resposta.json()
    except httpx.HTTPError as erro:
        return False, {"detail": str(erro)}


def historico_veiculo(placa):
    return _get(f"{VEHICLE}/vehicle/veiculos/{placa}/historico") or []


def obter_unidade(codigo):
    return _get(f"{AUTHZ}/authz/unidades/{codigo}")


def alterar_unidade(codigo, dados):
    try:
        resposta = httpx.patch(f"{AUTHZ}/authz/unidades/{codigo}", json=dados, timeout=TEMPOS)
        return resposta.status_code < 400, resposta.json()
    except httpx.HTTPError as erro:
        return False, {"detail": str(erro)}


def listar_decisoes(limite=100, placa=None):
    return _get(f"{AUTHZ}/authz/decisoes/historico", limite=limite, placa=placa) or []


def registrar_auditoria(tipo, ator_uuid=None, ator_descricao=None, detalhes=None,
                        correlacao_id=None):
    return _post(
        f"{AUDIT}/audit/eventos",
        {
            "tipo": tipo,
            "ator_uuid": ator_uuid,
            "ator_descricao": ator_descricao,
            "detalhes": detalhes,
            "correlacao_id": correlacao_id,
        },
    )


def listar_auditoria(limite=200):
    return _get(f"{AUDIT}/audit/eventos", limite=limite) or []


def estado_sync(unidade):
    return _get(f"{SYNC}/sync/estado/{unidade}") or {
        "unidade_codigo": unidade,
        "versao_local": 0,
        "versao_servidor": 0,
        "ultima_sync": None,
        "status": "indisponível",
    }


def estado_edge():
    return _get(f"{EDGE}/edge/estado")


def _post_autenticado(url, dados, jwt, tempo_limite=TEMPOS):
    try:
        resposta = httpx.post(
            url, json=dados, timeout=tempo_limite,
            headers={"Authorization": f"Bearer {jwt}"},
        )
        return resposta.status_code < 400, resposta.json()
    except httpx.HTTPError as erro:
        return False, {"detail": f"Serviço indisponível: {erro}"}
    except ValueError:
        return False, {"detail": "Resposta inválida do serviço"}


def listar_faixas():
    return _get(f"{MOVEMENT}/movement/faixas") or []


def criar_faixa(dados, jwt):
    return _post_autenticado(f"{MOVEMENT}/movement/faixas", dados, jwt)


def listar_motivos(contexto="MANUAL_INSERT"):
    return _get(f"{MOVEMENT}/movement/motivos", contexto=contexto) or []


def inserir_manual(faixa, dados, jwt):
    return _post_autenticado(
        f"{MOVEMENT}/movement/faixas/{faixa}/insercoes-manuais", dados, jwt,
        tempo_limite=httpx.Timeout(60.0, connect=0.5),
    )


def listar_passagens(faixa=None, placa=None, correlacao_id=None, limite=50):
    return _get(f"{MOVEMENT}/movement/passagens", faixa=faixa, placa=placa,
                correlacao_id=correlacao_id, limite=limite) or []


def listar_movimentacoes(status=None, placa=None, limite=100):
    return _get(f"{MOVEMENT}/movement/movimentacoes", status=status, placa=placa,
                limite=limite) or []


def resumo_movimento():
    return _get(f"{MOVEMENT}/movement/resumo")


def estado_outboxes():
    return {
        "vehicle": _get(f"{VEHICLE}/vehicle/outbox"),
        "movement": _get(f"{MOVEMENT}/movement/outbox"),
    }


def estado_replica_authz():
    return _get(f"{AUTHZ}/authz/replica")


def listar_auditoria_por_correlacao(correlacao_id):
    return _get(f"{AUDIT}/audit/eventos", correlacao_id=correlacao_id) or []


def saude_detalhada():
    estado = {}
    for nome, url in SERVICOS.items():
        try:
            resposta = httpx.get(f"{url}/health", timeout=1.5)
            estado[nome] = resposta.json() if resposta.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            estado[nome] = None
    return estado


def listar_veiculos_compostos(titular_uuid=None):
    veiculos = listar_veiculos(titular_uuid)
    cache = {}

    for veiculo in veiculos:
        uuid_titular = veiculo.get("titular_uuid")
        if uuid_titular and uuid_titular not in cache:
            cache[uuid_titular] = obter_usuario(uuid_titular)
        titular = cache.get(uuid_titular) or {}

        veiculo["titular"] = titular.get("nome") or "(titular indisponível)"
        veiculo["perfil"] = titular.get("perfil") or ""
        veiculo["cargo"] = titular.get("cargo") or (titular.get("perfil") or "").capitalize()
        veiculo["matricula"] = titular.get("matricula") or ""
        veiculo["unidade"] = veiculo.get("unidade_codigo")
        veiculo["suspenso_until"] = veiculo.get("suspenso_ate")
        veiculo["valid_until"] = veiculo.get("valido_ate")

    return veiculos


def saude_servicos():
    estado = {}
    for nome, url in SERVICOS.items():
        try:
            resposta = httpx.get(f"{url}/health", timeout=1.5)
            estado[nome] = resposta.status_code == 200
        except httpx.HTTPError:
            estado[nome] = False
    return estado
