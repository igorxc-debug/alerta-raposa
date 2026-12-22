
import json
import os
import urllib.request
import urllib.parse
from pathlib import Path
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

PROJECT = "cruzeiro-e553e"
COLLECTION = "Reward"

URL = (
    f"https://firestore.googleapis.com/v1/projects/{PROJECT}"
    f"/databases/(default)/documents/{COLLECTION}"
)

STATE_FILE = Path("data/seen_rewards.json")
OUTPUT_FILE = Path("diagnostico_reward.json")
BRASILIA = ZoneInfo("America/Sao_Paulo")


def decode_value(value):
    if not isinstance(value, dict):
        return value

    for key in (
        "stringValue", "integerValue", "doubleValue",
        "booleanValue", "timestampValue", "nullValue"
    ):
        if key in value:
            return value[key]

    if "mapValue" in value:
        fields = value["mapValue"].get("fields", {})
        return {k: decode_value(v) for k, v in fields.items()}

    if "arrayValue" in value:
        values = value["arrayValue"].get("values", [])
        return [decode_value(v) for v in values]

    return value


def consultar_firestore():
    documentos = []
    page_token = None

    while True:
        params = {"pageSize": 1000}

        if page_token:
            params["pageToken"] = page_token

        url = URL + "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "Alerta-Raposa/1.0"}
        )

        with urllib.request.urlopen(request, timeout=40) as response:
            dados = json.loads(response.read().decode("utf-8"))

        documentos.extend(dados.get("documents", []))
        page_token = dados.get("nextPageToken")

        if not page_token:
            break

    return documentos


def carregar_estado():
    if not STATE_FILE.exists():
        return None

    with STATE_FILE.open("r", encoding="utf-8") as arquivo:
        return json.load(arquivo)


def salvar_estado(estado):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)

    with STATE_FILE.open("w", encoding="utf-8") as arquivo:
        json.dump(estado, arquivo, ensure_ascii=False, indent=2)


def converter_data(valor):
    if not valor:
        return None

    data = datetime.fromisoformat(valor.replace("Z", "+00:00"))
    return data.astimezone(BRASILIA)


def enviar_telegram(mensagem):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]

    url = f"https://api.telegram.org/bot{token}/sendMessage"

    dados = {
        "chat_id": chat_id,
        "text": mensagem
    }

    requisicao = urllib.request.Request(
        url,
        data=json.dumps(dados).encode("utf-8"),
        headers={"Content-Type": "application/json"}
    )

    with urllib.request.urlopen(requisicao, timeout=30) as resposta:
        resultado = json.loads(resposta.read().decode("utf-8"))

    if not resultado.get("ok"):
        raise RuntimeError("Telegram não confirmou o envio.")

    print("Mensagem enviada ao Telegram.")


def mensagem_novo_produto(produto):
    inicio = converter_data(produto["inicio_utc"])

    abertura = (
        inicio.strftime("%d/%m/%Y às %H:%M")
        if inicio else "Não informada"
    )

    return (
        "🦊💙 ALERTA RAPOSA — NOVO PRODUTO!\n\n"
        f"🎁 {produto['nome']}\n"
        f"⭐ Estrelas: {produto['estrelas']}\n"
        f"🕒 Abertura: {abertura}\n"
        f"👤 Limite por sócio: {produto['limite_por_socio']}\n"
        f"🆔 ID: {produto['id']}"
    )


def mensagem_abertura(produto):
    inicio = converter_data(produto["inicio_utc"])

    return (
        "⏰🦊 ALERTA RAPOSA — ABERTURA EM ATÉ 5 MINUTOS!\n\n"
        f"🎁 {produto['nome']}\n"
        f"⭐ Estrelas: {produto['estrelas']}\n"
        f"🕒 Abertura: {inicio.strftime('%d/%m/%Y às %H:%M:%S')}\n"
        f"🆔 ID: {produto['id']}\n\n"
        "Prepare-se para o resgate!"
    )


def extrair_produto(documento):
    campos = {
        chave: decode_value(valor)
        for chave, valor in documento.get("fields", {}).items()
    }

    if campos.get("IsActive") is not True:
        return None

    if campos.get("DisplaySection__c") != "Produtos":
        return None

    itens = campos.get("ProductItems__r") or {}
    registros = itens.get("records") or []

    quantidade = sum(
        int(item.get("Quantity__c") or 0)
        for item in registros
    )

    return {
        "id": documento["name"].split("/")[-1],
        "nome": campos.get("Name"),
        "estrelas": campos.get("Points__c"),
        "inicio_utc": campos.get("StartDate__c"),
        "fim_utc": campos.get("EndDate__c"),
        "limite_por_socio": campos.get("LimitUser__c"),
        "quantidade_cadastrada": quantidade if registros else None,
        "criado_em": documento.get("createTime"),
        "atualizado_em": documento.get("updateTime"),
    }



def processar_comandos_telegram(produtos, estado, agora, novos):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id_autorizado = str(os.environ["TELEGRAM_CHAT_ID"])

    offset = estado.get("telegram_update_offset")

    parametros = {"timeout": 0}
    if offset is not None:
        parametros["offset"] = offset

    url = (
        f"https://api.telegram.org/bot{token}/getUpdates?"
        + urllib.parse.urlencode(parametros)
    )

    with urllib.request.urlopen(url, timeout=30) as resposta:
        dados = json.loads(resposta.read().decode("utf-8"))

    if not dados.get("ok"):
        raise RuntimeError("Não foi possível consultar os comandos do Telegram.")

    for update in dados.get("result", []):
        estado["telegram_update_offset"] = update["update_id"] + 1

        mensagem = update.get("message", {})
        chat = mensagem.get("chat", {})
        chat_id = str(chat.get("id", ""))

        if chat_id != chat_id_autorizado:
            continue

        texto = mensagem.get("text", "").split("@")[0].strip().lower()

        if texto in ("/ajuda", "/help"):
            resposta = (
                "🦊💙 ALERTA RAPOSA — COMANDOS\n\n"
                "/status - Situação do monitor\n"
                "/ultimos - Últimos produtos encontrados\n"
                "/ajuda - Lista de comandos"
            )

        elif texto == "/status":
                proximos = []

                for produto in produtos:
                    inicio = converter_data(produto["inicio_utc"])
                    fim = converter_data(produto["fim_utc"])

                    if inicio and inicio > agora and (fim is None or fim > agora):
                        proximos.append(produto)

                proximos.sort(key=lambda p: converter_data(p["inicio_utc"]))

                if proximos:
                    proximo = proximos[0]
                    abertura = converter_data(proximo["inicio_utc"])
                    proxima_linha = (
                        f"🎁 Próxima abertura: {proximo['nome']}\n"
                        f"🕒 {abertura.strftime('%d/%m/%Y às %H:%M')}"
                    )
                else:
                    proxima_linha = "📅 Nenhuma abertura futura identificada."

                resposta = (
                    "🦊💙 ALERTA RAPOSA — STATUS\n\n"
                    "✅ Monitor consultado nesta verificação.\n"
                    f"🕒 Horário: {agora.strftime('%d/%m/%Y %H:%M:%S')}\n"
                    f"🆕 Novos produtos encontrados nesta verificação: {len(novos)}\n"
                    f"📦 Produtos cadastrados como ativos no Firestore: {len(produtos)}\n"
                    f"{proxima_linha}\n\n"
                    "☁️ Monitoramento pelo GitHub Actions."
                )

        elif texto == "/ultimos":
            recentes = sorted(
                produtos,
                key=lambda p: p.get("criado_em") or "",
                reverse=True
            )[:5]

            if recentes:
                linhas = ["🦊💙 ÚLTIMOS PRODUTOS CADASTRADOS\n"]

                for produto in recentes:
                    inicio = converter_data(produto.get("inicio_utc"))
                    abertura = (
                        inicio.strftime("%d/%m/%Y %H:%M")
                        if inicio else "Não informada"
                    )

                    linhas.append(
                        f"🎁 {produto.get('nome')}\n"
                        f"⭐ {produto.get('estrelas')} estrelas\n"
                        f"🕒 Abertura: {abertura}\n"
                    )

                resposta = "\n".join(linhas)
            else:
                resposta = "Nenhum produto encontrado."

        else:
            continue

        enviar = {
            "chat_id": chat_id,
            "text": resposta
        }

        requisicao = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=json.dumps(enviar).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )

        with urllib.request.urlopen(requisicao, timeout=30) as retorno:
            resultado = json.loads(retorno.read().decode("utf-8"))

        if not resultado.get("ok"):
            raise RuntimeError("Falha ao responder ao comando do Telegram.")

        print(f"Comando respondido: {texto}")

def main():
    agora = datetime.now(timezone.utc).astimezone(BRASILIA)

    print("=" * 55)
    print("       ALERTA RAPOSA - MONITOR DE PRODUTOS")
    print("=" * 55)
    print("Horário de Brasília:", agora.strftime("%d/%m/%Y %H:%M:%S"))

    documentos = consultar_firestore()
    produtos = []

    for documento in documentos:
        produto = extrair_produto(documento)

        if produto:
            inicio = converter_data(produto["inicio_utc"])
            fim = converter_data(produto["fim_utc"])

            produto["inicio_brasilia"] = (
                inicio.isoformat() if inicio else None
            )
            produto["fim_brasilia"] = (
                fim.isoformat() if fim else None
            )

            produtos.append(produto)

    estado = carregar_estado()
    primeira_execucao = estado is None

    if primeira_execucao:
        estado = {
            "known_ids": [],
            "immediate_alerted": [],
            "preopen_alerted": []
        }

    estado.setdefault("known_ids", [])
    estado.setdefault("immediate_alerted", [])
    estado.setdefault("preopen_alerted", [])

    conhecidos = set(estado["known_ids"])
    alertas_imediatos = set(estado["immediate_alerted"])
    alertas_abertura = set(estado["preopen_alerted"])
    estado.setdefault("ultimo_heartbeat", None)

    novos = []
    futuros = []

    for produto in produtos:
        produto_id = produto["id"]
        inicio = converter_data(produto["inicio_utc"])
        fim = converter_data(produto["fim_utc"])

        if inicio and inicio > agora and (fim is None or fim > agora):
            futuros.append(produto)

        if produto_id not in conhecidos:
            if not primeira_execucao:
                enviar_telegram(mensagem_novo_produto(produto))
                alertas_imediatos.add(produto_id)
                novos.append(produto)

            conhecidos.add(produto_id)

    # Aviso antecipado: quando faltar até 30 minutos para abrir.
    for produto in produtos:
        produto_id = produto["id"]
        inicio = converter_data(produto["inicio_utc"])
        fim = converter_data(produto["fim_utc"])

        if not inicio or produto_id in alertas_abertura:
            continue

        faltam = inicio - agora

        if timedelta(0) < faltam <= timedelta(minutes=30):
            if fim is None or fim > agora:
                enviar_telegram(mensagem_abertura(produto))
                alertas_abertura.add(produto_id)

    processar_comandos_telegram(produtos, estado, agora, novos)  
    estado["known_ids"] = sorted(conhecidos)
    estado["immediate_alerted"] = sorted(alertas_imediatos)
    estado["preopen_alerted"] = sorted(alertas_abertura)

    ultimo_heartbeat = estado.get("ultimo_heartbeat")

    if ultimo_heartbeat:
        try:
            ultimo_heartbeat = datetime.fromisoformat(ultimo_heartbeat)
        except (TypeError, ValueError):
            ultimo_heartbeat = None

    if (
        ultimo_heartbeat is None
        or agora - ultimo_heartbeat >= timedelta(minutes=40)
    ):
        mensagem = (
            "🦊💙 ALERTA RAPOSA — MONITORAMENTO\n\n"
            "✅ Execução concluída com sucesso.\n"
            f"🕒 Última verificação: {agora.strftime('%d/%m/%Y às %H:%M:%S')}\n"
            f"📦 Produtos ativos cadastrados: {len(produtos)}\n"
            f"🆕 Novos produtos encontrados: {len(novos)}\n\n"
            "🛡️ Monitoramento continua ativo!"
        )

        enviar_telegram(mensagem)
        estado["ultimo_heartbeat"] = agora.isoformat()
    salvar_estado(estado)

    with OUTPUT_FILE.open("w", encoding="utf-8") as arquivo:
        json.dump(produtos, arquivo, ensure_ascii=False, indent=2)

    print(f"\nDocumentos consultados: {len(documentos)}")
    print(f"Produtos ativos na seção Produtos: {len(produtos)}")
    print(f"Novos IDs nesta execução: {len(novos)}")
    print(f"Produtos com abertura futura: {len(futuros)}")

    if primeira_execucao:
        print("\nPrimeira execução: cadastro inicial do histórico.")
        print("Nenhum alerta antigo foi enviado.")

    print("\n========== PRODUTOS COM ABERTURA FUTURA ==========")

    for produto in futuros:
        inicio = converter_data(produto["inicio_utc"])

        print("\n----------------------------------------")
        print("Produto:", produto["nome"])
        print("ID:", produto["id"])
        print("Estrelas:", produto["estrelas"])
        print("Abertura:", inicio.strftime("%d/%m/%Y %H:%M:%S"))
        print("Limite por sócio:", produto["limite_por_socio"])
        print("Quantidade cadastrada:", produto["quantidade_cadastrada"])

    print("\nHistórico atualizado em:", STATE_FILE)
    print("Diagnóstico salvo em:", OUTPUT_FILE)


if __name__ == "__main__":
    try:
        main()
    except Exception as erro:
        print("ERRO NO MONITOR:", str(erro))
        raise
