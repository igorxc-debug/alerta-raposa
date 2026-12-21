
import json
import urllib.request
import urllib.parse
from pathlib import Path
from datetime import datetime, timezone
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
        "inicio_brasilia": campos.get("StartDate__c"),
        "fim_brasilia": campos.get("EndDate__c"),
        "limite_por_socio": campos.get("LimitUser__c"),
        "quantidade_cadastrada": quantidade if registros else None,
        "criado_em": documento.get("createTime"),
        "atualizado_em": documento.get("updateTime"),
    }


def main():
    agora = datetime.now(timezone.utc)
    agora_brasilia = agora.astimezone(BRASILIA)

    print("=" * 55)
    print("       ALERTA RAPOSA - MONITOR DE PRODUTOS")
    print("=" * 55)
    print("Horário de Brasília:", agora_brasilia.strftime("%d/%m/%Y %H:%M:%S"))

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
        estado = {"known_ids": []}

    conhecidos = set(estado.get("known_ids", []))
    novos = []

    for produto in produtos:
        if produto["id"] not in conhecidos:
            novos.append(produto)
            conhecidos.add(produto["id"])

    estado["known_ids"] = sorted(conhecidos)
    salvar_estado(estado)

    futuros = []

    for produto in produtos:
        inicio = converter_data(produto["inicio_utc"])
        fim = converter_data(produto["fim_utc"])

        if inicio and inicio > agora_brasilia:
            if fim is None or fim > agora_brasilia:
                futuros.append(produto)

    with OUTPUT_FILE.open("w", encoding="utf-8") as arquivo:
        json.dump(produtos, arquivo, ensure_ascii=False, indent=2)

    print(f"\nDocumentos consultados: {len(documentos)}")
    print(f"Produtos ativos na seção Produtos: {len(produtos)}")
    print(f"Novos IDs nesta execução: {len(novos)}")
    print(f"Produtos com abertura futura: {len(futuros)}")

    if primeira_execucao:
        print("\nPRIMEIRA EXECUÇÃO: cadastro inicial do histórico.")
        print("Os produtos futuros abaixo serão exibidos para conferência.")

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

    if novos and not primeira_execucao:
        print("\n========== NOVOS PRODUTOS DETECTADOS ==========")

        for produto in novos:
            print("-", produto["nome"], "| ID:", produto["id"])

    print("\nHistórico atualizado em:", STATE_FILE)
    print("Diagnóstico salvo em:", OUTPUT_FILE)


if __name__ == "__main__":
    try:
        main()
    except Exception as erro:
        print("ERRO NO MONITOR:", str(erro))
        raise
