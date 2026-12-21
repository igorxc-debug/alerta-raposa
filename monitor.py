
import json
import urllib.request
import urllib.error

PROJECT = "cruzeiro-e553e"
COLLECTION = "Reward"

URL = (
    f"https://firestore.googleapis.com/v1/projects/{PROJECT}"
    f"/databases/(default)/documents/{COLLECTION}"
)


def decode_value(value):
    """Converte os tipos de valores do Firestore para Python."""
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


def get_documents():
    documents = []
    page_token = None

    while True:
        url = URL + "?pageSize=1000"

        if page_token:
            url += "&pageToken=" + page_token

        request = urllib.request.Request(
            url,
            headers={"User-Agent": "Alerta-Raposa/1.0"}
        )

        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.loads(response.read().decode("utf-8"))

        documents.extend(data.get("documents", []))
        page_token = data.get("nextPageToken")

        if not page_token:
            break

    return documents


def main():
    print("=" * 55)
    print("       ALERTA RAPOSA - DIAGNOSTICO FIRESTORE")
    print("=" * 55)

    documents = get_documents()

    print(f"\nDocumentos encontrados: {len(documents)}")

    products = []

    for document in documents:
        fields = {
            key: decode_value(value)
            for key, value in document.get("fields", {}).items()
        }

        if fields.get("IsActive") is not True:
            continue

        if fields.get("DisplaySection__c") != "Produtos":
            continue

        product = {
            "id": document["name"].split("/")[-1],
            "nome": fields.get("Name"),
            "nome_completo": fields.get("FullName__c"),
            "estrelas": fields.get("Points__c"),
            "ativo": fields.get("IsActive"),
            "secao": fields.get("DisplaySection__c"),
            "inicio": fields.get("StartDate__c"),
            "fim": fields.get("EndDate__c"),
            "limite_por_socio": fields.get("LimitUser__c"),
            "ultima_atualizacao": fields.get("LastModifiedTimestamp"),
            "criado_em": document.get("createTime"),
            "atualizado_em": document.get("updateTime"),
            "itens": fields.get("ProductItems__r")
        }

        products.append(product)

    print(f"\nProdutos ativos encontrados: {len(products)}")

    for product in products:
        print("\n" + "-" * 55)
        print(json.dumps(product, ensure_ascii=False, indent=2))

    with open("diagnostico_reward.json", "w", encoding="utf-8") as file:
        json.dump(products, file, ensure_ascii=False, indent=2)

    print("\nDiagnóstico salvo em diagnostico_reward.json")


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as error:
        print(f"Erro HTTP: {error.code}")
        print(error.read().decode("utf-8"))
    except Exception as error:
        print(f"Erro: {error}")
