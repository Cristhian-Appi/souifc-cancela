import os
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx

PORTA_AUTHZ = 8003
PORTA_MORTA = 8099


def cronometrar(funcao):
    inicio = time.perf_counter()
    try:
        resultado = funcao()
        erro = None
    except Exception as e:
        resultado = None
        erro = f"{type(e).__name__}: {e}"
    return round((time.perf_counter() - inicio) * 1000, 1), resultado, erro


def resolver(nome):
    print(f"\n  Resolução de '{nome}'")
    print("  " + "─" * 62)
    try:
        enderecos = socket.getaddrinfo(nome, PORTA_AUTHZ, proto=socket.IPPROTO_TCP)
    except socket.gaierror as erro:
        print(f"    falhou: {erro}")
        return []

    vistos = []
    for familia, _, _, _, destino in enderecos:
        rotulo = "IPv6" if familia == socket.AF_INET6 else "IPv4"
        print(f"    {rotulo}  {destino[0]}")
        vistos.append((familia, destino, rotulo))

    if len(vistos) > 1 and vistos[0][2] == "IPv6":
        print("\n    ATENÇÃO: IPv6 vem primeiro na lista. Se o serviço escuta")
        print("    apenas em IPv4 (0.0.0.0), o cliente tenta ::1 antes e pode")
        print("    esperar o tempo limite inteiro antes de cair para 127.0.0.1.")
    return vistos


def conectar_cru(endereco, familia, rotulo, timeout=3.0):
    def tentar():
        meia = socket.socket(familia, socket.SOCK_STREAM)
        meia.settimeout(timeout)
        try:
            meia.connect(endereco)
            return "conectou"
        finally:
            meia.close()

    ms, resultado, erro = cronometrar(tentar)
    estado = resultado or erro
    print(f"    {rotulo:5} {str(endereco[0]):22} {ms:8.1f} ms   {estado}")
    return ms


def testar_conexoes(titulo, porta):
    print(f"\n  Conexão TCP crua: {titulo} (porta {porta})")
    print("  " + "─" * 62)
    for familia, rotulo, host in (
        (socket.AF_INET6, "IPv6", "::1"),
        (socket.AF_INET, "IPv4", "127.0.0.1"),
    ):
        destino = (host, porta, 0, 0) if familia == socket.AF_INET6 else (host, porta)
        conectar_cru(destino, familia, rotulo)


def testar_http(titulo, url, tempos):
    print(f"\n  HTTP: {titulo}")
    print("  " + "─" * 62)
    print(f"    {url}")
    ms, resposta, erro = cronometrar(lambda: httpx.get(url, timeout=tempos))
    estado = f"HTTP {resposta.status_code}" if resposta else erro
    print(f"    {ms:8.1f} ms   {estado}")
    return ms


def main():
    print("═" * 68)
    print("  Diagnóstico de rede entre serviços")
    print("═" * 68)

    resolver("localhost")

    testar_conexoes("serviço NO AR", PORTA_AUTHZ)
    testar_conexoes("serviço FORA DO AR", PORTA_MORTA)

    padrao = httpx.Timeout(2.0)
    curto = httpx.Timeout(2.0, connect=0.5)

    print("\n" + "═" * 68)
    print("  Comparação: 'localhost' x '127.0.0.1', tempo limite padrão x curto")
    print("═" * 68)

    medidas = {}
    medidas["localhost no ar, limite padrão"] = testar_http(
        "localhost, serviço no ar, connect=2.0",
        f"http://localhost:{PORTA_AUTHZ}/health", padrao)
    medidas["127.0.0.1 no ar, limite padrão"] = testar_http(
        "127.0.0.1, serviço no ar, connect=2.0",
        f"http://127.0.0.1:{PORTA_AUTHZ}/health", padrao)
    medidas["localhost no ar, conexão curta"] = testar_http(
        "localhost, serviço no ar, connect=0.5",
        f"http://localhost:{PORTA_AUTHZ}/health", curto)

    medidas["localhost fora, limite padrão"] = testar_http(
        "localhost, serviço FORA, connect=2.0",
        f"http://localhost:{PORTA_MORTA}/health", padrao)
    medidas["127.0.0.1 fora, limite padrão"] = testar_http(
        "127.0.0.1, serviço FORA, connect=2.0",
        f"http://127.0.0.1:{PORTA_MORTA}/health", padrao)
    medidas["127.0.0.1 fora, conexão curta"] = testar_http(
        "127.0.0.1, serviço FORA, connect=0.5",
        f"http://127.0.0.1:{PORTA_MORTA}/health", curto)

    print("\n" + "═" * 68)
    print("  Resumo")
    print("═" * 68)
    for rotulo, ms in medidas.items():
        print(f"    {rotulo:36} {ms:9.1f} ms")

    print("\n  Como ler:")
    print("    - Se 'localhost' é muito mais lento que '127.0.0.1', a causa é")
    print("      a tentativa IPv6 e a correção é usar 127.0.0.1.")
    print("    - Se os dois são lentos mas a 'conexão curta' resolve, a causa")
    print("      é o aperto de mão TCP demorando (firewall descartando pacotes).")
    print("    - Se nada resolve, o gargalo está no servidor, não na rede.")
    print()


if __name__ == "__main__":
    sys.exit(main())
