import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import base64
import json
import queue
import re
import threading
from functools import wraps

from flask import (Flask, Response, jsonify, redirect, render_template,
                   request, session, url_for)

import clientes
from comum import eventos, seguranca

UNIDADE = os.environ.get("UNIDADE", "videira")

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET", "souifc-portal-dev")
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024

PLACA_ANTIGA = re.compile(r"^[A-Z]{3}\d{4}$")
PLACA_MERCOSUL = re.compile(r"^[A-Z]{3}\d[A-Z]\d{2}$")

ADMIN = {"administrador"}
OPERACAO = {"administrador", "vigilante"}

MODULOS = {
    "administrador": ["inicio", "guarita", "movimentacoes", "veiculos", "pessoas",
                      "decisoes", "auditoria", "arquitetura", "configuracoes"],
    "vigilante": ["inicio", "guarita", "movimentacoes", "veiculos", "decisoes"],
}
MODULOS_TITULAR = ["inicio", "meus-veiculos", "meus-acessos"]


cliente_mqtt = eventos.ClienteMQTT("portal").iniciar()
_filas_simulacao = {}
_trava_filas = threading.Lock()


def ao_receber_comando(comando):
    with _trava_filas:
        fila = _filas_simulacao.get(comando.get("correlacao_id"))
    if fila:
        fila.put(comando)


cliente_mqtt.assinar(eventos.TOPICO_CANCELA, ao_receber_comando)


def jwt_valido():
    if seguranca.validar_jwt(session.get("jwt", "")):
        return True
    ok, resposta = clientes.renovar(session.get("refresh", ""))
    if ok and seguranca.validar_jwt(resposta.get("access_token", "")):
        session["jwt"] = resposta["access_token"]
        return True
    return False


def login_necessario(funcao):
    @wraps(funcao)
    def envolvida(*args, **kwargs):
        if "usuario_uuid" not in session or not jwt_valido():
            session.clear()
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "erro": "Sessão expirada"}), 401
            return redirect(url_for("login"))
        return funcao(*args, **kwargs)

    return envolvida


def perfis(permitidos):
    def decorador(funcao):
        @wraps(funcao)
        def envolvida(*args, **kwargs):
            if session.get("perfil") not in permitidos:
                return jsonify({"ok": False, "erro": "Ação não permitida para o seu perfil"}), 403
            return funcao(*args, **kwargs)

        return envolvida

    return decorador


def usuario_atual():
    return {
        "uuid": session.get("usuario_uuid"),
        "nome": session.get("nome"),
        "matricula": session.get("matricula"),
        "perfil": session.get("perfil"),
        "cargo": session.get("cargo"),
        "unidade": session.get("unidade", UNIDADE),
    }


def eh_operacao():
    return session.get("perfil") in OPERACAO


def erro(resposta, padrao="Falha na operação"):
    detalhe = (resposta or {}).get("detail", padrao)
    if isinstance(detalhe, list):
        detalhe = "; ".join(str(d.get("msg", d)) for d in detalhe)
    return detalhe


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html", erro=None)

    matricula = request.form.get("matricula", "").strip()
    senha = request.form.get("senha", "")

    ok, resposta = clientes.autenticar(matricula, senha)
    if not ok:
        clientes.registrar_auditoria(
            "login_falho", detalhes=f"Tentativa com matrícula {matricula}"
        )
        return render_template("login.html", erro="Matrícula ou senha inválidos.")

    usuario = resposta["usuario"]
    session["usuario_uuid"] = usuario["uuid"]
    session["nome"] = usuario["nome"]
    session["matricula"] = usuario["matricula"]
    session["perfil"] = usuario["perfil"]
    session["cargo"] = usuario["cargo"]
    session["unidade"] = usuario["unidade_codigo"]
    session["jwt"] = resposta["access_token"]
    session["refresh"] = resposta["refresh_token"]

    clientes.registrar_auditoria(
        "login", ator_uuid=usuario["uuid"], ator_descricao=usuario["nome"],
        detalhes=f"Login de {usuario['nome']} ({usuario['matricula']})",
    )
    return redirect(url_for("index"))


@app.route("/logout")
def logout():
    if session.get("refresh"):
        clientes.encerrar_sessao(session["refresh"])
    if session.get("usuario_uuid"):
        clientes.registrar_auditoria(
            "logout", ator_uuid=session["usuario_uuid"], ator_descricao=session.get("nome"),
            detalhes=f"Logout de {session.get('nome')}",
        )
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_necessario
def index():
    return render_template("app.html", campus=UNIDADE.title())


@app.route("/api/token/refresh", methods=["POST"])
@login_necessario
def renovar_token():
    ok, resposta = clientes.renovar(session.get("refresh", ""))
    if not ok:
        return jsonify({"ok": False, "erro": "Não foi possível renovar o token"}), 401
    session["jwt"] = resposta["access_token"]
    return jsonify({"ok": True, "payload": seguranca.decodificar_sem_validar(resposta["access_token"])})


@app.route("/api/eu")
@login_necessario
def eu():
    perfil = session.get("perfil")
    return jsonify({
        "usuario": usuario_atual(),
        "jwt": seguranca.decodificar_sem_validar(session.get("jwt", "")),
        "modulos": MODULOS.get(perfil, MODULOS_TITULAR),
        "unidade": UNIDADE,
    })


def _meus_veiculos():
    return clientes.listar_veiculos_compostos(titular_uuid=session["usuario_uuid"])


@app.route("/api/painel")
@login_necessario
def painel():
    if not eh_operacao():
        meus = _meus_veiculos()
        placas = {v["placa"] for v in meus}
        decisoes = [d for d in clientes.listar_decisoes(limite=300) if d["placa"] in placas]
        no_campus = [m for m in clientes.listar_movimentacoes(status="DENTRO", limite=500)
                     if m["placa"] in placas]
        return jsonify({"veiculos": meus, "decisoes": decisoes[:10], "no_campus": no_campus})

    return jsonify({
        "saude": clientes.saude_servicos(),
        "broker": cliente_mqtt.conectado,
        "edge": clientes.estado_edge(),
        "sync": clientes.estado_sync(UNIDADE),
        "movimento": clientes.resumo_movimento(),
        "decisoes": clientes.listar_decisoes(limite=8),
        "faixas": clientes.listar_faixas(),
    })


@app.route("/api/faixas")
@login_necessario
@perfis(OPERACAO)
def faixas():
    return jsonify(clientes.listar_faixas())


@app.route("/api/faixas", methods=["POST"])
@login_necessario
@perfis(ADMIN)
def criar_faixa():
    dados = request.json or {}
    ok, resposta = clientes.criar_faixa(
        {"codigo": dados.get("codigo", ""), "nome": dados.get("nome", ""),
         "sentido": dados.get("sentido", "")},
        session["jwt"],
    )
    if not ok:
        return jsonify({"ok": False, "erro": erro(resposta)}), 400
    return jsonify({"ok": True, "faixa": resposta})


@app.route("/api/motivos")
@login_necessario
@perfis(OPERACAO)
def motivos():
    return jsonify(clientes.listar_motivos(request.args.get("contexto", "MANUAL_INSERT")))


@app.route("/api/faixas/<codigo>/insercao-manual", methods=["POST"])
@login_necessario
@perfis(OPERACAO)
def insercao_manual(codigo):
    placa = request.form.get("placa", "")
    try:
        codigo_motivo = int(request.form.get("codigo_motivo", ""))
    except ValueError:
        return jsonify({"ok": False, "erro": "Escolha o motivo da inserção manual"}), 400

    dados = {"placa": placa, "codigo_motivo": codigo_motivo}
    foto = request.files.get("foto")
    if foto and foto.filename:
        if foto.mimetype not in ("image/jpeg", "image/png", "image/webp"):
            return jsonify({"ok": False, "erro": "Foto deve ser JPEG, PNG ou WebP"}), 400
        dados["imagem_base64"] = base64.b64encode(foto.read()).decode("ascii")
        dados["imagem_tipo"] = foto.mimetype

    ok, resposta = clientes.inserir_manual(codigo, dados, session["jwt"])
    if not ok:
        return jsonify({"ok": False, "erro": erro(resposta)}), 400
    return jsonify({"ok": True, "passagem": resposta})


@app.route("/api/passagens")
@login_necessario
@perfis(OPERACAO)
def passagens():
    return jsonify(clientes.listar_passagens(
        faixa=request.args.get("faixa") or None,
        placa=request.args.get("placa") or None,
        limite=request.args.get("limite", 30),
    ))


@app.route("/api/movimentacoes")
@login_necessario
@perfis(OPERACAO)
def movimentacoes():
    return jsonify(clientes.listar_movimentacoes(
        status=request.args.get("status") or None,
        placa=request.args.get("placa") or None,
        limite=request.args.get("limite", 100),
    ))


@app.route("/api/veiculos")
@login_necessario
def veiculos():
    if eh_operacao():
        return jsonify(clientes.listar_veiculos_compostos())
    return jsonify(_meus_veiculos())


@app.route("/api/cadastrar", methods=["POST"])
@login_necessario
def cadastrar():
    dados = request.json or {}
    placa = dados.get("placa", "").upper().replace("-", "").replace(" ", "")

    if not (PLACA_ANTIGA.match(placa) or PLACA_MERCOSUL.match(placa)):
        return jsonify({"ok": False, "erro": f"Formato inválido '{placa}'. Use ABC1234 ou ABC1D23."})

    usuario = usuario_atual()
    titular_uuid = usuario["uuid"]
    titular = usuario

    if usuario["perfil"] == "administrador":
        matricula = (dados.get("matricula_titular") or "").strip()
        if matricula:
            encontrados = clientes.listar_usuarios(matricula=matricula)
            if not encontrados:
                return jsonify({
                    "ok": False, "erro": f"Usuário com matrícula {matricula} não encontrado."
                })
            titular = encontrados[0]
            titular_uuid = titular["uuid"]
    elif usuario["perfil"] == "vigilante":
        return jsonify({"ok": False, "erro": "Vigilante não cadastra veículos"}), 403

    ok, resposta = clientes.cadastrar_veiculo({
        "placa": placa,
        "titular_uuid": titular_uuid,
        "modelo": dados.get("modelo", "").strip(),
        "cor": dados.get("cor", "").strip(),
        "observacoes": dados.get("observacoes", "").strip(),
        "unidade_codigo": (dados.get("unidade") or UNIDADE).strip() or UNIDADE,
        "valido_ate": (dados.get("valid_until") or "").strip() or None,
        "ator_uuid": usuario["uuid"],
    })

    if not ok:
        return jsonify({"ok": False, "erro": erro(resposta, "Falha no cadastro")})

    return jsonify({"ok": True, "msg": f"Placa {placa} cadastrada para {titular.get('nome')}."})


@app.route("/api/veiculos/<placa>/remover", methods=["POST"])
@login_necessario
@perfis(ADMIN)
def remover(placa):
    ok, resposta = clientes.remover_veiculo(placa, session["usuario_uuid"])
    return jsonify({"ok": ok, "msg": f"Veículo {placa} removido.",
                    "erro": erro(resposta) if not ok else None})


@app.route("/api/veiculos/<placa>/suspender", methods=["POST"])
@login_necessario
@perfis(ADMIN)
def suspender(placa):
    dados = request.json or {}
    ok, resposta = clientes.suspender_veiculo(
        placa, (dados.get("suspenso_until") or "").strip() or None, session["usuario_uuid"]
    )
    return jsonify({"ok": ok, "msg": f"Veículo {placa} suspenso.",
                    "erro": erro(resposta) if not ok else None})


@app.route("/api/veiculos/<placa>/reativar", methods=["POST"])
@login_necessario
@perfis(ADMIN)
def reativar(placa):
    ok, resposta = clientes.reativar_veiculo(placa, session["usuario_uuid"])
    return jsonify({"ok": ok, "msg": f"Veículo {placa} reativado.",
                    "erro": erro(resposta) if not ok else None})


@app.route("/api/historico/<placa>")
@login_necessario
def historico(placa):
    if not eh_operacao() and placa.upper() not in {v["placa"] for v in _meus_veiculos()}:
        return jsonify({"ok": False, "erro": "Veículo de outro titular"}), 403
    return jsonify(clientes.historico_veiculo(placa))


@app.route("/api/usuarios")
@login_necessario
@perfis(ADMIN)
def usuarios():
    return jsonify(clientes.listar_usuarios())


@app.route("/api/decisoes")
@login_necessario
def decisoes():
    limite = request.args.get("limite", 100)
    if eh_operacao():
        return jsonify(clientes.listar_decisoes(limite=limite))
    placas = {v["placa"] for v in _meus_veiculos()}
    return jsonify([d for d in clientes.listar_decisoes(limite=500) if d["placa"] in placas])


@app.route("/api/unidade")
@login_necessario
@perfis(ADMIN)
def unidade():
    return jsonify(clientes.obter_unidade(UNIDADE) or {})


@app.route("/api/unidade/horario", methods=["POST"])
@login_necessario
@perfis(ADMIN)
def alterar_horario():
    dados = request.json or {}
    ok, resposta = clientes.alterar_unidade(UNIDADE, {
        "horario_abertura": dados.get("abertura"),
        "horario_fechamento": dados.get("fechamento"),
        "restricao_horario": bool(dados.get("restricao")),
    })
    return jsonify({"ok": ok, **(resposta if ok else {"erro": erro(resposta)})})


@app.route("/api/auditoria")
@login_necessario
@perfis(ADMIN)
def auditoria():
    return jsonify(clientes.listar_auditoria(limite=request.args.get("limite", 200)))


@app.route("/api/rastreio/<correlacao_id>")
@login_necessario
@perfis(ADMIN)
def rastreio(correlacao_id):
    decisoes_cadeia = [d for d in clientes.listar_decisoes(limite=500)
                       if d.get("correlacao_id") == correlacao_id]
    return jsonify({
        "correlacao_id": correlacao_id,
        "passagens": clientes.listar_passagens(correlacao_id=correlacao_id),
        "decisoes": decisoes_cadeia,
        "auditoria": clientes.listar_auditoria_por_correlacao(correlacao_id),
    })


@app.route("/api/sync")
@login_necessario
def sync():
    return jsonify(clientes.estado_sync(UNIDADE))


@app.route("/api/saude")
@login_necessario
def saude():
    return jsonify(clientes.saude_servicos())


@app.route("/api/arquitetura")
@login_necessario
@perfis(ADMIN)
def arquitetura():
    return jsonify({
        "servicos": clientes.saude_detalhada(),
        "broker": cliente_mqtt.conectado,
        "edge": clientes.estado_edge(),
        "outbox": clientes.estado_outboxes(),
        "replica_authz": clientes.estado_replica_authz(),
        "sync": clientes.estado_sync(UNIDADE),
        "topicos": {
            "percepcao": eventos.TOPICO_PERCEPCAO,
            "cancela_entrada": eventos.TOPICO_CANCELA,
            "cancela_saida": eventos.topico_cancela_faixa("saida-01"),
            "decisao": eventos.TOPICO_DECISAO,
            "movimento": "souifc/eventos/movement/{entrada,saida,excecao}",
        },
    })


@app.route("/api/simular")
@login_necessario
@perfis(ADMIN)
def simular():
    placa = request.args.get("placa", "").upper().strip().replace("-", "")
    if not placa:
        return jsonify({"erro": "Placa não informada"}), 400

    correlacao_id = eventos.novo_id()
    fila = queue.Queue()
    with _trava_filas:
        _filas_simulacao[correlacao_id] = fila

    def gerar():
        def evt(passo, mensagem, extra=None):
            dado = {"step": passo, "msg": mensagem}
            if extra:
                dado.update(extra)
            return f"data: {json.dumps(dado, ensure_ascii=False)}\n\n"

        try:
            yield evt("inicio", f"Veículo na guarita: placa {placa}")

            evento = {
                "evento_id": eventos.novo_id(),
                "correlacao_id": correlacao_id,
                "ocorrido_em": eventos.agora_iso(),
                "unidade": UNIDADE,
                "placa": placa,
                "confianca": "ALTA",
                "origem": "simulacao_portal",
            }

            if not cliente_mqtt.conectado:
                yield evt("erro", "Broker MQTT indisponível: o evento não pôde ser publicado.")
                return

            cliente_mqtt.publicar(eventos.TOPICO_PERCEPCAO, evento)
            yield evt(
                "publicado",
                f"Evento publicado em {eventos.TOPICO_PERCEPCAO}",
                {"correlacao": correlacao_id},
            )
            yield evt("aguardando", "Edge Agent processando a decisão...")

            try:
                comando = fila.get(timeout=12)
            except queue.Empty:
                yield evt("erro", "Nenhum comando recebido. O Edge Agent está no ar?")
                return

            modo = comando.get("modo", "?")
            if modo == "ONLINE":
                yield evt("modo", "Consulta ao Authorization Service respondida: modo ONLINE")
            else:
                yield evt(
                    "modo",
                    "Serviço central indisponível: decisão pela réplica local (modo OFFLINE)",
                )

            yield evt(
                "decisao",
                f"{'ACESSO AUTORIZADO' if comando['decisao'] == 'conceder' else 'ACESSO NEGADO'}"
                f": {comando['motivo']}",
                {
                    "autorizado": comando["decisao"] == "conceder",
                    "motivo": comando["motivo"],
                    "modo": modo,
                    "titular": comando.get("titular"),
                    "cargo": comando.get("cargo"),
                    "matricula": comando.get("matricula"),
                    "latencia": comando.get("latencia_ms"),
                },
            )
            yield evt(
                "cancela",
                f"Comando publicado: {comando['acao']}"
                f" ({comando.get('latencia_ms')} ms, correlação {correlacao_id[:8]})",
                {"acao": comando["acao"]},
            )
            yield evt("fim", "Fluxo concluído.")
        finally:
            with _trava_filas:
                _filas_simulacao.pop(correlacao_id, None)

    return Response(gerar(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


if __name__ == "__main__":
    print("=" * 62)
    print("  Portal SouIFC: http://localhost:8080")
    print("  Login: 0000001 / 123456 (administrador)")
    print("        3000001 / 123456 (vigilante da guarita)")
    print("=" * 62)
    app.run(host="0.0.0.0", port=8080, threaded=True, debug=False)
