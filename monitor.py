import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

PROJECT = "cruzeiro-e553e"
COLLECTION = "Reward"
BASE_URL = f"https://firestore.googleapis.com/v1/projects/{PROJECT}/databases/(default)/documents"
LIST_URL = f"{BASE_URL}/{COLLECTION}"
QUERY_URL = f"{BASE_URL}:runQuery"

STATE_FILE = Path("data/seen_rewards.json")
OUTPUT_FILE = Path("diagnostico_reward.json")
BRASILIA = ZoneInfo("America/Sao_Paulo")

POLL_SECONDS = int(os.getenv("INTERVALO_CONSULTA_SEGUNDOS", "60"))
RUN_MINUTES = int(os.getenv("DURACAO_MINUTOS", "28"))
HEARTBEAT_MINUTES = 40
OPENING_REMINDER_MINUTES = 30
TELEGRAM_LONG_POLL_SECONDS = 15


def http_json(url, data=None, timeout=30, headers=None, retries=3):
    """Requisições HTTP com tentativas para falhas temporárias."""
    last_error = None
    for attempt in range(retries):
        request = urllib.request.Request(
            url,
            data=data,
            headers=headers or {},
            method="POST" if data is not None else "GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            if 400 <= exc.code < 500 and exc.code != 429:
                raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
            last_error = RuntimeError(f"HTTP {exc.code}: {detail}")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            last_error = RuntimeError(f"Falha temporária de conexão: {exc}")
        if attempt < retries - 1:
            delay = 2 * (attempt + 1)
            print(f"Tentativa {attempt + 1}/{retries} falhou; nova tentativa em {delay}s.")
            time.sleep(delay)
    raise last_error or RuntimeError("Falha HTTP sem detalhe.")


def decode_value(value):
    if not isinstance(value, dict):
        return value
    for key in ("stringValue", "integerValue", "doubleValue", "booleanValue",
                "timestampValue", "nullValue"):
        if key in value:
            raw = value[key]
            if key == "integerValue":
                return int(raw)
            if key == "doubleValue":
                return float(raw)
            if key == "nullValue":
                return None
            return raw
    if "mapValue" in value:
        return {k: decode_value(v) for k, v in value["mapValue"].get("fields", {}).items()}
    if "arrayValue" in value:
        return [decode_value(v) for v in value["arrayValue"].get("values", [])]
    return value


def consultar_firestore():
    """Consulta somente documentos ativos; filtra a seção Produtos localmente."""
    query = {
        "structuredQuery": {
            "from": [{"collectionId": COLLECTION}],
            "where": {
                "fieldFilter": {
                    "field": {"fieldPath": "IsActive"},
                    "op": "EQUAL",
                    "value": {"booleanValue": True},
                }
            },
        }
    }
    rows = http_json(
        QUERY_URL,
        data=json.dumps(query).encode("utf-8"),
        timeout=45,
        headers={"Content-Type": "application/json", "User-Agent": "Alerta-Raposa/2.0"},
    )
    docs = []
    for row in rows:
        doc = row.get("document")
        if doc:
            docs.append(doc)
    return docs


def carregar_estado():
    if not STATE_FILE.exists():
        return None
    with STATE_FILE.open("r", encoding="utf-8") as file:
        return json.load(file)


def salvar_estado(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = STATE_FILE.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=2)
    temporary.replace(STATE_FILE)


def converter_data(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(BRASILIA)
    except (ValueError, TypeError, AttributeError):
        return None


def agora_brasilia():
    return datetime.now(timezone.utc).astimezone(BRASILIA)


def extrair_produto(document):
    fields = {key: decode_value(value) for key, value in document.get("fields", {}).items()}
    if fields.get("IsActive") is not True:
        return None
    if fields.get("DisplaySection__c") != "Produtos":
        return None

    related = fields.get("ProductItems__r") or {}
    records = related.get("records") or [] if isinstance(related, dict) else []
    quantity = sum(int(item.get("Quantity__c") or 0) for item in records if isinstance(item, dict))

    return {
        "id": document["name"].split("/")[-1],
        "nome": fields.get("Name") or fields.get("FullName__c") or "(sem nome)",
        "estrelas": fields.get("Points__c"),
        "inicio_utc": fields.get("StartDate__c"),
        "fim_utc": fields.get("EndDate__c"),
        "limite_por_socio": fields.get("LimitUser__c"),
        "quantidade_cadastrada": quantity if records else None,
        "criado_em": document.get("createTime"),
        "atualizado_em": document.get("updateTime"),
        "imagem": fields.get("ImageUrl__c") or fields.get("ModalImageUrl__c"),
    }


def enviar_telegram(text, chat_ids=None, imagem=None):
    """Envia foto com legenda quando há URL; se falhar, envia texto normalmente."""
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    recipients = chat_ids or get_chat_ids()
    for chat_id in recipients:
        enviado_com_foto = False
        if imagem:
            try:
                http_json(
                    f"https://api.telegram.org/bot{token}/sendPhoto",
                    data=json.dumps({
                        "chat_id": chat_id,
                        "photo": imagem,
                        "caption": text[:1024],
                    }, ensure_ascii=False).encode("utf-8"),
                    timeout=30,
                    headers={"Content-Type": "application/json"},
                    retries=1,
                )
                enviado_com_foto = True
            except Exception as exc:
                print(f"Não foi possível enviar a foto; enviando texto: {exc}")
        if not enviado_com_foto:
            http_json(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data=json.dumps({"chat_id": chat_id, "text": text}, ensure_ascii=False).encode("utf-8"),
                timeout=30,
                headers={"Content-Type": "application/json"},
            )
    print(f"Mensagem enviada para {len(recipients)} chat(s).")


def get_chat_ids():
    # Mantém compatibilidade com o Secret atual e permite adicionar mais chats depois.
    raw = os.getenv("TELEGRAM_CHAT_IDS") or os.getenv("TELEGRAM_CHAT_ID", "")
    ids = [part.strip() for part in raw.split(",") if part.strip()]
    if not ids:
        raise RuntimeError("Configure TELEGRAM_CHAT_ID ou TELEGRAM_CHAT_IDS nos Secrets.")
    return ids


def mensagem_novo_produto(product):
    start = converter_data(product.get("inicio_utc"))
    opening = start.strftime("%d/%m/%Y às %H:%M") if start else "Não informada"
    return (
        "🦊💙 ALERTA RAPOSA — NOVO PRODUTO!\n\n"
        f"🎁 {product['nome']}\n"
        f"⭐ Estrelas: {product.get('estrelas')}\n"
        f"🕒 Abertura: {opening}\n"
        f"👤 Limite por sócio: {product.get('limite_por_socio')}\n"
        f"🆔 ID: {product['id']}"
    )


def mensagem_abertura(product):
    start = converter_data(product.get("inicio_utc"))
    opening = start.strftime("%d/%m/%Y às %H:%M:%S") if start else "Não informada"
    return (
        "⏰🦊 ALERTA RAPOSA — ABERTURA EM ATÉ 30 MINUTOS!\n\n"
        f"🎁 {product['nome']}\n"
        f"⭐ Estrelas: {product.get('estrelas')}\n"
        f"🕒 Abertura: {opening}\n"
        f"🆔 ID: {product['id']}\n\nPrepare-se para o resgate!"
    )


def processar_snapshot(documents, state, first_run=False):
    now = agora_brasilia()
    products = []
    for doc in documents:
        product = extrair_produto(doc)
        if product:
            products.append(product)

    known = set(state.get("known_ids", []))
    opening_alerted = set(state.get("preopen_alerted", []))
    starts = state.setdefault("starts_by_id", {})
    new_products = []

    for product in products:
        product_id = product["id"]
        start_raw = product.get("inicio_utc")
        old_start = starts.get(product_id)

        if product_id not in known:
            if not first_run:
                enviar_telegram(mensagem_novo_produto(product), imagem=product.get("imagem"))
                new_products.append(product)
            known.add(product_id)
        elif old_start is not None and start_raw != old_start:
            new_start = converter_data(start_raw)
            if new_start and new_start > now:
                enviar_telegram(
                    "📅🦊 ALERTA RAPOSA — HORÁRIO ALTERADO!\n\n"
                    f"🎁 {product['nome']}\n"
                    f"🕒 Novo horário: {new_start.strftime('%d/%m/%Y às %H:%M:%S')}\n"
                    f"🆔 ID: {product_id}"
                )
                opening_alerted.discard(product_id)

        starts[product_id] = start_raw

    for product in products:
        product_id = product["id"]
        start = converter_data(product.get("inicio_utc"))
        end = converter_data(product.get("fim_utc"))
        if (start and now < start <= now + timedelta(minutes=OPENING_REMINDER_MINUTES)
                and product_id not in opening_alerted and (end is None or end > now)):
            enviar_telegram(mensagem_abertura(product), imagem=product.get("imagem"))
            opening_alerted.add(product_id)

    state["known_ids"] = sorted(known)
    state["preopen_alerted"] = sorted(opening_alerted)
    state["starts_by_id"] = starts
    state["products_snapshot"] = products
    state["last_check"] = now.isoformat()
    state["last_check_count"] = len(products)
    return products, new_products


def texto_status(products, state):
    now = agora_brasilia()
    future = []
    for product in products:
        start = converter_data(product.get("inicio_utc"))
        end = converter_data(product.get("fim_utc"))
        if start and start > now and (end is None or end > now):
            future.append((start, product))
    future.sort(key=lambda item: item[0])
    next_line = "📅 Nenhuma abertura futura identificada."
    if future:
        start, product = future[0]
        next_line = (
            f"🎁 Próxima abertura: {product['nome']}\n"
            f"🕒 {start.strftime('%d/%m/%Y às %H:%M')}"
        )
    last = state.get("last_check")
    last_text = converter_data(last)
    last_text = last_text.strftime("%d/%m/%Y %H:%M:%S") if last_text else "Ainda não consultado"
    return (
        "🦊💙 ALERTA RAPOSA — STATUS\n\n"
        f"✅ Monitor ativo nesta execução.\n"
        f"🕒 Última consulta: {last_text}\n"
        f"📦 Produtos cadastrados como ativos: {len(products)}\n"
        f"🆕 Novos produtos nesta última consulta: {state.get('last_new_count', 0)}\n"
        f"{next_line}\n\n"
        "☁️ Monitoramento pelo GitHub Actions."
    )


def processar_comando(text, products, state):
    command = text.strip().split()[0].split("@")[0].lower() if text.strip() else ""
    if command in ("/ajuda", "/help", "/start"):
        return (
            "🦊💙 ALERTA RAPOSA — COMANDOS\n\n"
            "/status - Situação do monitor\n"
            "/ultimos - Cinco produtos cadastrados mais recentemente\n"
            "/ajuda - Lista de comandos"
        )
    if command == "/status":
        return texto_status(products, state)
    if command == "/ultimos":
        recent = sorted(products, key=lambda p: p.get("criado_em") or "", reverse=True)[:5]
        if not recent:
            return [("Nenhum produto encontrado.", None)]
        messages = []
        for index, product in enumerate(recent, start=1):
            start = converter_data(product.get("inicio_utc"))
            opening = start.strftime("%d/%m/%Y às %H:%M") if start else "Não informada"
            caption = (
                f"🦊💙 ÚLTIMOS PRODUTOS — {index}/{len(recent)}\n\n"
                f"🎁 {product.get('nome')}\n"
                f"⭐ Estrelas: {product.get('estrelas')}\n"
                f"🕒 Abertura: {opening}\n"
                f"🆔 ID: {product.get('id')}"
            )
            messages.append((caption, product.get("imagem")))
        return messages
    return None


def telegram_get_updates(offset, wait_seconds=TELEGRAM_LONG_POLL_SECONDS):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    params = {"timeout": int(wait_seconds), "allowed_updates": json.dumps(["message"])}
    if offset is not None:
        params["offset"] = offset
    url = f"https://api.telegram.org/bot{token}/getUpdates?" + urllib.parse.urlencode(params)
    result = http_json(url, timeout=int(wait_seconds) + 15)
    if not result.get("ok"):
        raise RuntimeError("Telegram não confirmou a consulta de mensagens.")
    return result.get("result", [])


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("Secret TELEGRAM_BOT_TOKEN não configurado.")
    allowed_chats = set(get_chat_ids())

    state = carregar_estado()
    first_run = state is None
    if state is None:
        state = {}
    # Compatibilidade com o histórico atual do Alerta Raposa.
    state.setdefault("known_ids", [])
    state.setdefault("immediate_alerted", [])
    state.setdefault("preopen_alerted", [])
    state.setdefault("ultimo_heartbeat", None)
    state.setdefault("telegram_update_offset", None)
    state.setdefault("starts_by_id", {})

    run_until = time.monotonic() + RUN_MINUTES * 60
    next_product_check = 0
    offset = state.get("telegram_update_offset")
    products = state.get("products_snapshot", [])
    last_heartbeat = state.get("ultimo_heartbeat")

    if last_heartbeat:
        try:
            last_heartbeat = datetime.fromisoformat(last_heartbeat)
        except (TypeError, ValueError):
            last_heartbeat = None

    print(f"ALERTA RAPOSA 2.0 iniciado. Consulta a cada {POLL_SECONDS}s.")
    print(f"Esta execução ficará ativa por aproximadamente {RUN_MINUTES} minutos.")

    while time.monotonic() < run_until:
        now_mono = time.monotonic()

        if now_mono >= next_product_check:
            try:
                docs = consultar_firestore()
                products, new_products = processar_snapshot(docs, state, first_run=first_run)
                first_run = False
                state.pop("firestore_error_notified", None)
                state["last_new_count"] = len(new_products)
                print(f"Consulta concluída: {len(docs)} documentos ativos; {len(products)} produtos.")
                next_product_check = time.monotonic() + POLL_SECONDS
                # Persistência local contínua; cache será salvo ao fim da execução.
                salvar_estado(state)
            except Exception as exc:
                print(f"Falha na consulta dos produtos: {exc}")
                if not state.get("firestore_error_notified"):
                    try:
                        enviar_telegram(
                            "⚠️ ALERTA RAPOSA — FALHA NA CONSULTA\n\n"
                            "Não consegui atualizar os produtos nesta tentativa. "
                            "Vou tentar novamente automaticamente."
                        )
                        state["firestore_error_notified"] = True
                        salvar_estado(state)
                    except Exception as telegram_exc:
                        print(f"Também não foi possível avisar pelo Telegram: {telegram_exc}")
                next_product_check = time.monotonic() + POLL_SECONDS

        now = agora_brasilia()
        last_heartbeat = state.get("ultimo_heartbeat")
        if last_heartbeat:
            try:
                last_heartbeat = datetime.fromisoformat(last_heartbeat)
            except (TypeError, ValueError):
                last_heartbeat = None
        if last_heartbeat is None or now - last_heartbeat >= timedelta(minutes=HEARTBEAT_MINUTES):
            heartbeat = (
                "🦊💙 ALERTA RAPOSA — MONITORAMENTO\n\n"
                "✅ Monitor em execução.\n"
                f"🕒 Horário: {now.strftime('%d/%m/%Y às %H:%M:%S')}\n"
                f"📦 Produtos cadastrados como ativos: {len(products)}\n"
                f"🆕 Novos produtos na última consulta: {state.get('last_new_count', 0)}\n\n"
                "🛡️ Monitoramento continua ativo!"
            )
            try:
                enviar_telegram(heartbeat)
                state["ultimo_heartbeat"] = now.isoformat()
                salvar_estado(state)
            except Exception as exc:
                print(f"Falha ao enviar heartbeat; haverá nova tentativa no próximo ciclo: {exc}")

        # Long polling: o bot recebe comandos sem esperar a próxima consulta de produtos.
        wait_seconds = min(
            TELEGRAM_LONG_POLL_SECONDS,
            max(1, int(run_until - time.monotonic())),
            max(1, int(next_product_check - time.monotonic())),
        )
        try:
            updates = telegram_get_updates(offset, wait_seconds)
            for update in updates:
                offset = update["update_id"] + 1
                state["telegram_update_offset"] = offset
                message = update.get("message") or {}
                chat_id = str((message.get("chat") or {}).get("id", ""))
                if chat_id not in allowed_chats:
                    continue
                text = message.get("text") or ""
                response = processar_comando(text, products, state)
                if response:
                    if isinstance(response, list):
                        for caption, photo_url in response:
                            enviar_telegram(caption, [chat_id], imagem=photo_url)
                    else:
                        enviar_telegram(response, [chat_id])
            if updates:
                salvar_estado(state)
        except Exception as exc:
            print(f"Falha ao consultar/responder Telegram: {exc}")
            time.sleep(3)

    salvar_estado(state)
    with OUTPUT_FILE.open("w", encoding="utf-8") as file:
        json.dump(products, file, ensure_ascii=False, indent=2)
    print("Execução contínua encerrada normalmente.")


if __name__ == "__main__":
    main()
