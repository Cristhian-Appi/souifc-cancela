import base64
import datetime
import hashlib
import hmac
import json
import os
import secrets

CHAVE_SECRETA = os.environ.get("SOUIFC_SECRET", "souifc-identity-service-secret-2025")

MINUTOS_TOKEN_ACESSO = 15
DIAS_TOKEN_RENOVACAO = 7


ALGORITMO_SENHA = "pbkdf2_sha256"
ITERACOES_SENHA = 600_000


def hash_senha(senha, sal=None, iteracoes=ITERACOES_SENHA):
    sal = sal or secrets.token_bytes(16)
    resumo = hashlib.pbkdf2_hmac("sha256", senha.encode("utf-8"), sal, iteracoes)
    return f"{ALGORITMO_SENHA}${iteracoes}${sal.hex()}${resumo.hex()}"


def verificar_senha(senha, hash_armazenado):
    if hash_armazenado.startswith(ALGORITMO_SENHA + "$"):
        _, iteracoes, sal_hex, _ = hash_armazenado.split("$")
        calculado = hash_senha(senha, bytes.fromhex(sal_hex), int(iteracoes))
        return hmac.compare_digest(calculado, hash_armazenado)
    legado = hashlib.sha256(senha.encode("utf-8")).hexdigest()
    return hmac.compare_digest(legado, hash_armazenado)


def _b64_encode(dados):
    return base64.urlsafe_b64encode(dados).rstrip(b"=").decode("ascii")


def _b64_decode(texto):
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def gerar_jwt(payload, minutos=MINUTOS_TOKEN_ACESSO):
    cabecalho = {"alg": "HS256", "typ": "JWT"}
    agora = datetime.datetime.utcnow()

    corpo = dict(payload)
    corpo["iat"] = agora.isoformat()
    corpo["exp"] = (agora + datetime.timedelta(minutes=minutos)).isoformat()

    h = _b64_encode(json.dumps(cabecalho, separators=(",", ":")).encode())
    p = _b64_encode(json.dumps(corpo, separators=(",", ":")).encode())
    assinatura = hmac.new(CHAVE_SECRETA.encode(), f"{h}.{p}".encode(), hashlib.sha256).digest()
    return f"{h}.{p}.{_b64_encode(assinatura)}"


def validar_jwt(token):
    try:
        h, p, s = token.split(".")
    except (ValueError, AttributeError):
        return None

    esperada = _b64_encode(
        hmac.new(CHAVE_SECRETA.encode(), f"{h}.{p}".encode(), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(esperada, s):
        return None

    try:
        payload = json.loads(_b64_decode(p))
        expira = datetime.datetime.fromisoformat(payload["exp"])
    except Exception:
        return None

    if datetime.datetime.utcnow() > expira:
        return None
    return payload


def decodificar_sem_validar(token):
    try:
        _, p, _ = token.split(".")
        return json.loads(_b64_decode(p))
    except Exception:
        return None


def gerar_token_renovacao():
    return secrets.token_urlsafe(32)


def expiracao_token_renovacao():
    limite = datetime.datetime.now() + datetime.timedelta(days=DIAS_TOKEN_RENOVACAO)
    return limite.strftime("%Y-%m-%dT%H:%M:%S")
