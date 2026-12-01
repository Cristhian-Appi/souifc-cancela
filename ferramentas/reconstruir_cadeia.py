import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from comum.banco import caminho


def abrir(nome):
    conexao = sqlite3.connect(caminho(nome))
    conexao.row_factory = sqlite3.Row
    return conexao


def coletar(correlacao_id):
    eventos = []

    conexao = abrir("authz.db")
    for linha in conexao.execute(
        "SELECT * FROM log_acessos WHERE correlacao_id = ?", (correlacao_id,)
    ):
        eventos.append({
            "origem": "authz.db / log_acessos",
            "timestamp": linha["timestamp"],
            "descricao": (
                f"Decisão [{linha['modo']}]: "
                f"{'AUTORIZADO' if linha['autorizado'] else 'NEGADO'}: {linha['motivo']}"
            ),
        })
    conexao.close()

    conexao = abrir("audit.db")
    for linha in conexao.execute(
        "SELECT * FROM audit_log WHERE correlacao_id = ?", (correlacao_id,)
    ):
        eventos.append({
            "origem": "audit.db / audit_log",
            "timestamp": linha["timestamp"],
            "descricao": f"[{linha['tipo']}] {linha['detalhes']}",
        })
    conexao.close()

    try:
        conexao = abrir("edge_cache.db")
        for linha in conexao.execute(
            "SELECT * FROM decisoes_pendentes WHERE correlacao_id = ?", (correlacao_id,)
        ):
            estado = "enviada" if linha["enviado_em"] else "aguardando envio"
            eventos.append({
                "origem": "edge_cache.db / decisoes_pendentes",
                "timestamp": linha["timestamp"],
                "descricao": f"Decisão off-line registrada na borda ({estado})",
            })
        conexao.close()
    except sqlite3.Error:
        pass

    return sorted(eventos, key=lambda e: e["timestamp"])


def imprimir(correlacao_id):
    eventos = coletar(correlacao_id)
    print(f"\n  Correlação {correlacao_id}")
    print("  " + "─" * 70)
    if not eventos:
        print("  Nenhum registro encontrado.")
        return 0

    for evento in eventos:
        print(f"  {evento['timestamp'][11:23]}  {evento['descricao']}")
        print(f"  {'':12}  └─ {evento['origem']}")
    print(f"\n  {len(eventos)} registro(s) em {len({e['origem'] for e in eventos})} banco(s).")
    return len(eventos)


def ultimas(n):
    conexao = abrir("authz.db")
    linhas = conexao.execute(
        "SELECT DISTINCT correlacao_id, placa, timestamp FROM log_acessos "
        "WHERE correlacao_id IS NOT NULL ORDER BY id DESC LIMIT ?",
        (n,),
    ).fetchall()
    conexao.close()

    for linha in linhas:
        print(f"\n═══ {linha['placa']} ═══")
        imprimir(linha["correlacao_id"])


def completude():
    conexao = abrir("authz.db")
    decisoes = conexao.execute(
        "SELECT correlacao_id, modo FROM log_acessos WHERE correlacao_id IS NOT NULL"
    ).fetchall()
    conexao.close()

    total = len(decisoes)
    completas = 0
    for linha in decisoes:
        eventos = coletar(linha["correlacao_id"])
        origens = {e["origem"].split(" / ")[0] for e in eventos}
        if "authz.db" in origens and "audit.db" in origens:
            completas += 1

    print("\n  Completude da trilha de auditoria (Tabela 6)")
    print("  " + "─" * 50)
    print(f"  Decisões registradas                    {total}")
    print(f"  Com cadeia completa reconstruível       {completas}")
    if total:
        print(f"  Proporção                               {completas / total:.1%}")


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    if sys.argv[1] == "--ultimas":
        ultimas(int(sys.argv[2]) if len(sys.argv) > 2 else 5)
    elif sys.argv[1] == "--completude":
        completude()
    else:
        imprimir(sys.argv[1])
    return 0


if __name__ == "__main__":
    sys.exit(main())
