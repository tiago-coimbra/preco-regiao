"""Busca anúncios reais de ZAP Imóveis e VivaReal (via Apify) e grava anuncios.json para o app.

Roda no GitHub Actions. Precisa do segredo APIFY_TOKEN.
Variáveis opcionais: UF (padrão MG), CIDADE (padrão Betim), MAX_ITENS ("1000" ou "venda,aluguel", ex.: "0,400"),
ORCAMENTO_USD (padrão 4.50: nunca passa do crédito gratuito do Apify).
Só guarda o necessário para o preço: nome e telefone de quem anunciou são descartados (LGPD).
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ATOR = "jungle_synthesizer~brazil-vivareal-zap-imoveis-scraper"
API = "https://api.apify.com/v2"
TOKEN = os.environ.get("APIFY_TOKEN", "").strip()
UF = os.environ.get("UF", "MG")
CIDADE = os.environ.get("CIDADE", "Betim")
# MAX_ITENS: "1100" = 1100 de venda e 1100 de aluguel; "0,400" = só aluguel (venda mantém o arquivo anterior)
_mx = [p.strip() for p in str(os.environ.get("MAX_ITENS") or "1000").split(",")]
MAX = {"SALE": int(_mx[0] or 0), "RENTAL": int((_mx[1] if len(_mx) > 1 else _mx[0]) or 0)}

# Trava de orçamento: o piloto só usa o crédito gratuito do Apify (US$ 5/mês, renova todo dia 10).
# Preço do robô: ~US$ 0,10 por execução + US$ 0,002 por anúncio. Limite com folga: US$ 4,50.
ORCAMENTO = float(os.environ.get("ORCAMENTO_USD") or 4.50)
CUSTO_EXEC, CUSTO_ITEM = 0.10, 0.002


def custo(m):
    return sum(CUSTO_EXEC + CUSTO_ITEM * n for n in m.values() if n > 0)


while custo(MAX) > ORCAMENTO:
    maior = max(MAX, key=MAX.get)
    MAX[maior] -= 50

# O robô usa nomes como APARTMENT, PENTHOUSE, HOME, CONDOMINIUM, RESIDENTIAL_ALLOTMENT_LAND,
# SHED_DEPOSIT_WAREHOUSE, OFFICE... O tipo é reconhecido por palavra-chave, na ordem abaixo.
TIPOS = [
    (("ALLOTMENT", "LAND", "LOTE", "TERRENO"), "lote"),
    (("WAREHOUSE", "SHED", "DEPOSIT", "GALPAO", "COMMERCIAL_BUILDING", "COMMERCIAL_PROPERTY", "BUSINESS"), "galpao"),
    (("OFFICE", "STORE", "SALA", "LOJA", "CONSULTORIO", "CLINIC"), "sala"),
    (("APARTMENT", "PENTHOUSE", "FLAT", "KITNET", "STUDIO", "LOFT", "DUPLEX", "TRIPLEX"), "apto"),
    (("HOME", "HOUSE", "CONDOMINIUM", "VILLAGE", "SOBRADO", "CASA"), "casa"),
]
PORTAIS = {"ZAP": "ZAP", "VIVAREAL": "VivaReal", "VIVA_REAL": "VivaReal"}


def chamar(metodo, caminho, corpo=None):
    dados = json.dumps(corpo).encode() if corpo is not None else None
    req = urllib.request.Request(
        API + caminho,
        data=dados,
        method=metodo,
        headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode())


def rodar(finalidade):
    if MAX[finalidade] <= 0:
        print(f"{finalidade}: pulado (MAX_ITENS = 0)", flush=True)
        return []
    entrada = {
        "portal": "BOTH",
        "business": finalidade,
        "propertyType": "",
        "state": UF,
        "city": CIDADE,
        "maxItems": MAX[finalidade],
    }
    run = chamar("POST", f"/acts/{ATOR}/runs", entrada)["data"]
    print(f"{finalidade}: execução {run['id']} iniciada", flush=True)
    inicio = time.time()
    while run["status"] in ("READY", "RUNNING"):
        if time.time() - inicio > 50 * 60:
            raise SystemExit(f"{finalidade}: passou de 50 minutos, abortando")
        time.sleep(20)
        run = chamar("GET", f"/actor-runs/{run['id']}")["data"]
    if run["status"] != "SUCCEEDED":
        raise SystemExit(f"{finalidade}: execução terminou como {run['status']}")
    itens, offset = [], 0
    while True:
        q = urllib.parse.urlencode({"clean": "true", "format": "json", "offset": offset, "limit": 1000})
        lote = chamar("GET", f"/datasets/{run['defaultDatasetId']}/items?{q}")
        itens += lote
        if len(lote) < 1000:
            break
        offset += 1000
    print(f"{finalidade}: {len(itens)} anúncios recebidos", flush=True)
    return itens


def num(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = "".join(c for c in str(v) if c.isdigit() or c in ",.")
    if not s:
        return None
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def tipo_de(v):
    v = str(v or "").upper()
    for chaves, tipo in TIPOS:
        if any(c in v for c in chaves):
            return tipo
    return None


def limpar(r, fin_padrao):
    tipo = tipo_de(r.get("property_type"))
    preco = num(r.get("price"))
    area = num(r.get("area_useful")) or num(r.get("area_total"))
    la, lo = num(r.get("latitude")), num(r.get("longitude"))
    if not (tipo and preco and area) or area < 10:
        return None
    if la and lo:
        la, lo = -abs(la), -abs(lo)  # Brasil: latitude e longitude negativas
    else:
        la = lo = None  # sem coordenada: recebe a posição média do bairro depois
    neg = str(r.get("business") or fin_padrao).upper()
    fin = "aluguel" if "RENT" in neg else "venda"
    lt = str(r.get("listing_type") or "").upper()
    url = str(r.get("url") or "")
    data = str(r.get("listed_at") or "")[:10]
    return {
        "i": str(r.get("listing_id") or url)[-40:],
        "k": tipo,
        "f": fin,
        "c": "novo" if ("DEVELOPMENT" in lt or "LAUNCH" in lt) else "usado",
        "la": round(la, 5) if la else None,
        "lo": round(lo, 5) if lo else None,
        "a": round(area),
        "q": int(num(r.get("bedrooms")) or 0),
        "p": round(preco),
        "b": str(r.get("address_neighborhood") or "").strip()[:40],
        "s": PORTAIS.get(str(r.get("portal") or "").upper().replace(" ", ""), "ZAP"),
        "u": url if url.startswith("https://") else "",
        "d": data,
    }


def main():
    if not TOKEN:
        raise SystemExit("Falta o segredo APIFY_TOKEN no GitHub (Settings > Secrets and variables > Actions)")
    print(f"Limite desta rodada: venda {MAX['SALE']}, aluguel {MAX['RENTAL']} "
          f"(custo máximo estimado US$ {custo(MAX):.2f} de US$ {ORCAMENTO:.2f})", flush=True)
    vistos, saida, brutos = set(), [], []
    for fin in ("SALE", "RENTAL"):
        brutos += [(r, fin) for r in rodar(fin)]
    ignorados = {}
    for r, fin in brutos:
        x = limpar(r, fin)
        if not x:
            t = str(r.get("property_type") or "sem tipo")
            ignorados[t] = ignorados.get(t, 0) + 1
            continue
        chave = (x["f"], x["k"], x["b"], x["a"], x["p"])
        if chave in vistos:  # o mesmo imóvel costuma aparecer no ZAP e no VivaReal
            continue
        vistos.add(chave)
        saida.append(x)
    # Anúncios sem coordenada: posição média dos anúncios do mesmo bairro (marcados como aproximados)
    soma = {}
    for x in saida:
        if x["la"] and x["b"]:
            s = soma.setdefault(x["b"], [0.0, 0.0, 0])
            s[0] += x["la"]; s[1] += x["lo"]; s[2] += 1
    sem_local = 0
    for x in saida:
        if not x["la"]:
            s = soma.get(x["b"])
            if s:
                x["la"], x["lo"], x["ap"] = round(s[0] / s[2], 5), round(s[1] / s[2], 5), 1
            else:
                sem_local += 1
    saida = [x for x in saida if x["la"]]
    print(f"Recebidos {len(brutos)}, aproveitados {len(saida)}, "
          f"com local aproximado {sum(1 for x in saida if x.get('ap'))}, sem local {sem_local}", flush=True)
    if ignorados:
        print("Ignorados por tipo ou dados faltando:", ignorados, flush=True)
    # Se uma finalidade não trouxe nada nesta rodada, mantém os anúncios anteriores dela
    try:
        with open("anuncios.json", encoding="utf-8") as f:
            antigos = json.load(f).get("itens", [])
    except (OSError, ValueError):
        antigos = []
    for fin in ("venda", "aluguel"):
        if not any(x["f"] == fin for x in saida):
            manter = [x for x in antigos if x.get("f") == fin]
            saida += manter
            print(f"{fin}: nada novo nesta rodada; mantidos {len(manter)} anúncios anteriores", flush=True)
    if not saida:
        raise SystemExit("Nenhum anúncio válido; o arquivo anterior foi mantido")
    doc = {
        "atualizado": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "cidade": f"{CIDADE}/{UF}",
        "fonte": "ZAP Imóveis e VivaReal",
        "n": len(saida),
        "itens": saida,
    }
    with open("anuncios.json", "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    print(f"anuncios.json gravado com {len(saida)} anúncios", flush=True)


if __name__ == "__main__":
    sys.exit(main())
