import json
import os
import signal
import socket
import subprocess
import sys
import time

RAIZ = os.path.dirname(os.path.abspath(__file__))
ARQUIVO_PIDS = os.path.join(RAIZ, "dados", "processos.json")

SERVICOS = [
    ("identity-service", "central/identity_service/main.py", 8001),
    ("vehicle-service", "central/vehicle_service/main.py", 8002),
    ("authorization-service", "central/authorization_service/main.py", 8003),
    ("audit-service", "central/audit_service/main.py", 8004),
    ("sync-service", "central/sync_service/main.py", 8005),
    ("movement-service", "central/movement_service/main.py", 8007),
    ("edge-agent", "edge/edge_agent/main.py", 8006),
    ("portal", "portal/main.py", 8080),
]

processos = []


def porta_ocupada(porta):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as meia:
        meia.settimeout(0.4)
        return meia.connect_ex(("127.0.0.1", porta)) == 0


def conferir_portas(lista):
    ocupadas = [(nome, porta) for nome, _, porta in lista if porta_ocupada(porta)]
    if not ocupadas:
        return True

    print("\n  ATENÇÃO: há processo(s) já escutando nestas portas:\n")
    for nome, porta in ocupadas:
        print(f"    porta {porta}  ({nome})")
    print("\n  Provavelmente sobrou um processo de uma execução anterior.")
    print("  Encerre antes de subir de novo:\n")
    print("    Windows:       Get-Process python | Stop-Process -Force")
    print("    Linux/macOS:   pkill -f souifc-cancela\n")
    return False


def subir(nome, caminho_script, porta):
    ambiente = dict(os.environ)
    ambiente["PYTHONPATH"] = RAIZ + os.pathsep + ambiente.get("PYTHONPATH", "")
    ambiente["PYTHONUNBUFFERED"] = "1"
    ambiente["PYTHONIOENCODING"] = "utf-8"

    processo = subprocess.Popen(
        [sys.executable, os.path.join(RAIZ, caminho_script)],
        cwd=os.path.dirname(os.path.join(RAIZ, caminho_script)),
        env=ambiente,
    )
    processos.append((nome, processo, porta))
    registrar_pids()
    return processo


def registrar_pids():
    os.makedirs(os.path.dirname(ARQUIVO_PIDS), exist_ok=True)
    mapa = {
        nome: {"pid": processo.pid, "porta": porta, "script": script}
        for (nome, processo, porta), (_, script, _) in zip(processos, SERVICOS)
    }
    with open(ARQUIVO_PIDS, "w", encoding="utf-8") as saida:
        json.dump(mapa, saida, indent=2)


def encerrar(*_):
    print("\n\nEncerrando os processos...")
    for nome, processo, _porta in processos:
        if processo.poll() is None:
            processo.terminate()
    time.sleep(1.5)
    for nome, processo, _porta in processos:
        if processo.poll() is None:
            processo.kill()
    print("Todos encerrados.")
    sys.exit(0)


def main():
    sem_portal = "--sem-portal" in sys.argv
    lista = SERVICOS[:-1] if sem_portal else SERVICOS

    signal.signal(signal.SIGINT, encerrar)
    signal.signal(signal.SIGTERM, encerrar)

    print("=" * 62)
    print("  Plataforma SouIFC: arquitetura distribuída")
    print("=" * 62)

    if not conferir_portas(lista):
        return 1

    for nome, script, porta in lista:
        subir(nome, script, porta)
        print(f"  {nome:24} porta {porta}")
        time.sleep(1.2)

    print("=" * 62)
    print("  Portal:    http://localhost:8080")
    print("  Contratos: http://localhost:800X/docs  (X = 1 a 7)")
    print("  movement-service exige o MySQL: docker compose up -d mysql")
    print("  Carga inicial, em outro terminal: python init_dados.py")
    print("  Ctrl+C encerra tudo.")
    print("=" * 62)

    try:
        while True:
            time.sleep(2)
            for nome, processo, porta in processos:
                if processo.poll() is not None:
                    print(f"  [!] {nome} terminou com código {processo.returncode}")
                    processos.remove((nome, processo, porta))
    except KeyboardInterrupt:
        encerrar()


if __name__ == "__main__":
    main()
