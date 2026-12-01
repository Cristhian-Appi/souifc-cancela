import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from comum.banco import PASTA_DADOS, caminho

BANCOS = [
    ("identity.db", "Identity Service", "identidade e credenciais"),
    ("vehicle.db", "Vehicle Service", "cadastro veicular"),
    ("authz.db", "Authorization Service", "decisão de acesso"),
    ("audit.db", "Audit Log Service", "trilha de auditoria"),
    ("sync.db", "Sync Service", "controle de versões"),
    ("edge_cache.db", "Edge Agent (borda)", "réplica local da unidade"),
]


def abrir(nome):
    conexao = sqlite3.connect(caminho(nome))
    conexao.row_factory = sqlite3.Row
    return conexao


def tabelas(conexao):
    return [
        linha["name"]
        for linha in conexao.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]


def contar(conexao, tabela):
    try:
        return conexao.execute(f"SELECT COUNT(*) AS n FROM {tabela}").fetchone()["n"]
    except sqlite3.Error:
        return "?"


def panorama():
    print("\n" + "═" * 72)
    print(f"  Os seis bancos: pasta: {PASTA_DADOS}")
    print("═" * 72)

    for arquivo, servico, papel in BANCOS:
        caminho_completo = caminho(arquivo)
        if not os.path.exists(caminho_completo):
            print(f"\n  {arquivo:16} AUSENTE (o serviço já rodou?)")
            continue

        tamanho = os.path.getsize(caminho_completo) / 1024
        print(f"\n  \033[1m{arquivo}\033[0m  ({tamanho:.0f} KB): {servico}")
        print(f"  {papel}")
        print("  " + "─" * 68)

        conexao = abrir(arquivo)
        for tabela in tabelas(conexao):
            marca = "  (infra)" if tabela in ("outbox", "eventos_processados") else ""
            print(f"    {tabela:22} {str(contar(conexao, tabela)):>6} registro(s){marca}")
        conexao.close()

    print("\n  Repare: são seis ARQUIVOS distintos. Nenhum serviço abre o do outro.")


def mapa_tabelas():
    print("\n" + "═" * 72)
    print("  Qual tabela vive em qual banco")
    print("═" * 72)

    ocorrencias = {}
    for arquivo, _, _ in BANCOS:
        if not os.path.exists(caminho(arquivo)):
            continue
        conexao = abrir(arquivo)
        for tabela in tabelas(conexao):
            ocorrencias.setdefault(tabela, []).append(arquivo)
        conexao.close()

    infraestrutura = {"outbox", "eventos_processados"}
    print()
    for tabela in sorted(ocorrencias):
        bancos = ocorrencias[tabela]
        if tabela in infraestrutura:
            nota = "infraestrutura (outbox/idempotência), pode repetir"
        elif tabela == "veiculos_replica" and len(bancos) > 1:
            nota = "RÉPLICAS INDEPENDENTES: cada serviço tem a sua cópia"
        elif len(bancos) > 1:
            nota = "\033[31m*** COMPARTILHADA: ISSO SERIA UMA VIOLAÇÃO ***\033[0m"
        else:
            nota = ""
        print(f"  {tabela:22} {', '.join(bancos)}")
        if nota:
            print(f"  {'':22} {nota}")

    print("\n  Uma tabela de domínio em dois bancos seria violação da regra 1.")
    print("  veiculos_replica aparece duas vezes, mas são cópias independentes:")
    print("  cada uma no seu arquivo, alimentada por eventos, nunca compartilhada.")


def chaves_estrangeiras():
    print("\n" + "═" * 72)
    print("  Todas as chaves estrangeiras do sistema")
    print("═" * 72)

    propriedade = {
        "identity.db": {"usuarios", "refresh_tokens"},
        "vehicle.db": {"veiculos", "veiculos_historico", "outbox"},
        "authz.db": {"unidades", "veiculos_replica", "log_acessos", "eventos_processados"},
        "audit.db": {"audit_log", "eventos_processados"},
        "sync.db": {"sync_control", "eventos_processados"},
        "edge_cache.db": {"veiculos_replica", "unidade_replica", "decisoes_pendentes",
                          "eventos_processados"},
    }

    total = 0
    violacoes = 0
    print()
    for arquivo, _, _ in BANCOS:
        if not os.path.exists(caminho(arquivo)):
            continue
        conexao = abrir(arquivo)
        for tabela in tabelas(conexao):
            try:
                for fk in conexao.execute(f"PRAGMA foreign_key_list('{tabela}')"):
                    total += 1
                    destino = fk["table"]
                    interna = destino in propriedade.get(arquivo, set())
                    marca = "interna  OK" if interna else "\033[31mCRUZA FRONTEIRA\033[0m"
                    if not interna:
                        violacoes += 1
                    print(f"  {arquivo:16} {tabela}.{fk['from']} -> {destino}.{fk['to']}"
                          f"   [{marca}]")
            except sqlite3.Error:
                pass
        conexao.close()

    print(f"\n  {total} chave(s) estrangeira(s), {violacoes} cruzando fronteira de serviço.")
    print("  Esperado: ZERO cruzando. Referências entre contextos usam UUID opaco.")

    try:
        conexao = abrir("vehicle.db")
        linha = conexao.execute(
            "SELECT placa, titular_uuid FROM veiculos LIMIT 1"
        ).fetchone()
        conexao.close()
        if linha:
            print(f"\n  Exemplo de referência opaca:")
            print(f"    vehicle.db / veiculos: placa {linha['placa']} "
                  f"-> titular_uuid {linha['titular_uuid']}")
            print(f"    Esse UUID aponta para identity.db, mas NÃO há FK nem join:")
            print(f"    o Vehicle Service não enxerga a tabela usuarios.")
    except sqlite3.Error:
        pass


def rastrear_placa(placa):
    placa = placa.upper()
    print("\n" + "═" * 72)
    print(f"  A placa {placa} vista por cada serviço")
    print("═" * 72)

    consultas = [
        ("vehicle.db", "veiculos",
         "SELECT placa, status, suspenso_ate, valido_ate, versao, titular_uuid "
         "FROM veiculos WHERE placa = ?"),
        ("authz.db", "veiculos_replica",
         "SELECT placa, status, suspenso_ate, titular_nome, versao "
         "FROM veiculos_replica WHERE placa = ?"),
        ("edge_cache.db", "veiculos_replica",
         "SELECT placa, status, suspenso_ate, titular_nome, versao "
         "FROM veiculos_replica WHERE placa = ?"),
        ("authz.db", "log_acessos",
         "SELECT placa, autorizado, motivo, modo, timestamp "
         "FROM log_acessos WHERE placa = ? ORDER BY id DESC LIMIT 3"),
    ]

    for arquivo, tabela, sql in consultas:
        if not os.path.exists(caminho(arquivo)):
            continue
        print(f"\n  \033[1m{arquivo} / {tabela}\033[0m")
        conexao = abrir(arquivo)
        try:
            linhas = conexao.execute(sql, (placa,)).fetchall()
            if not linhas:
                print("    (não encontrada)")
            for linha in linhas:
                itens = [f"{chave}={linha[chave]}" for chave in linha.keys()]
                print("    " + "  ".join(itens))
        except sqlite3.Error as erro:
            print(f"    erro: {erro}")
        conexao.close()

    print("\n  Repare que o Vehicle Service guarda titular_uuid (opaco), enquanto")
    print("  as réplicas guardam titular_nome já resolvido: desnormalização")
    print("  deliberada, para que a decisão não dependa do Identity Service.")


def main():
    if "--tabelas" in sys.argv:
        mapa_tabelas()
    elif "--fk" in sys.argv:
        chaves_estrangeiras()
    elif "--placa" in sys.argv:
        indice = sys.argv.index("--placa")
        if indice + 1 < len(sys.argv):
            rastrear_placa(sys.argv[indice + 1])
        else:
            print("Informe a placa: --placa ABC1234")
            return 1
    else:
        panorama()
        mapa_tabelas()
        chaves_estrangeiras()
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
