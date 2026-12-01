import datetime


def avaliar_acesso(veiculo, unidade, unidade_codigo, agora=None):
    agora = agora or datetime.datetime.now()

    if not veiculo or not veiculo.get("ativo", True):
        return {"autorizado": False, "motivo": "Placa não cadastrada no sistema"}

    if veiculo.get("status") == "suspenso":
        suspenso_ate = veiculo.get("suspenso_ate")
        if suspenso_ate:
            limite = datetime.datetime.fromisoformat(suspenso_ate)
            if agora < limite:
                return {
                    "autorizado": False,
                    "motivo": f"Acesso suspenso até {limite.strftime('%d/%m/%Y %H:%M')}",
                }
        else:
            return {"autorizado": False, "motivo": "Acesso suspenso administrativamente"}

    valido_ate = veiculo.get("valido_ate")
    if valido_ate:
        expira = datetime.datetime.fromisoformat(valido_ate)
        if agora > expira:
            return {
                "autorizado": False,
                "motivo": f"Acesso expirado em {expira.strftime('%d/%m/%Y %H:%M')}",
            }

    unidade_veiculo = veiculo.get("unidade_codigo")
    if unidade_veiculo not in (unidade_codigo, "todas"):
        return {
            "autorizado": False,
            "motivo": f"Veículo autorizado apenas para a unidade '{unidade_veiculo}'",
        }

    if unidade and unidade.get("restricao_horario"):
        hora = agora.time()
        abertura = datetime.datetime.strptime(unidade["horario_abertura"], "%H:%M").time()
        fechamento = datetime.datetime.strptime(unidade["horario_fechamento"], "%H:%M").time()
        if not (abertura <= hora <= fechamento):
            return {
                "autorizado": False,
                "motivo": (
                    f"Fora do horário permitido "
                    f"({unidade['horario_abertura']}–{unidade['horario_fechamento']})"
                ),
            }

    perfil = veiculo.get("titular_perfil") or ""
    cargo = veiculo.get("titular_cargo") or perfil.capitalize()
    return {
        "autorizado": True,
        "motivo": "Acesso autorizado",
        "titular": veiculo.get("titular_nome"),
        "perfil": perfil,
        "cargo": cargo,
        "matricula": veiculo.get("titular_matricula"),
        "unidade": unidade_veiculo,
    }
