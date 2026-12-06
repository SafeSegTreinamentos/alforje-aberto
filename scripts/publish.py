"""Alforje Aberto — publicador automático.

Pega o próximo post da fila (posts/fila/*.json), busca fotos livres no
Wikimedia Commons, monta o carrossel 1080x1350 e publica no Instagram
pela API oficial da Meta.

Variáveis de ambiente:
  IG_USER_TOKEN  token de usuário (Facebook Login) com instagram_content_publish
  DRY_RUN=1      só monta as imagens, não publica
"""
import html
import json
import os
import re
import subprocess
import sys
import textwrap
import time
from io import BytesIO
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
FILA = ROOT / "posts" / "fila"
PUBLICADOS = ROOT / "posts" / "publicados"
MEDIA = ROOT / "media"
FONTS = ROOT / "fonts"
REPO_RAW = "https://raw.githubusercontent.com/SafeSegTreinamentos/alforje-aberto/main"
GRAPH = "https://graph.facebook.com/v27.0"
UA = {"User-Agent": "AlforjeAbertoBot/1.0 (https://github.com/SafeSegTreinamentos/alforje-aberto)"}

W, H = 1080, 1350
BRANCO = (255, 255, 255)

# Paletas vibrantes: cada post usa uma, em rodízio pelo número do post.
TEMAS = [
    {"nome": "por-do-sol", "cor": (255, 88, 30), "pop": (230, 36, 90), "sol": (255, 204, 0), "noite": (44, 16, 30), "fundo": ((255, 146, 28), (214, 34, 84))},
    {"nome": "litoral", "cor": (0, 168, 160), "pop": (255, 94, 98), "sol": (255, 212, 0), "noite": (6, 38, 58), "fundo": ((0, 196, 172), (0, 104, 196))},
    {"nome": "pista", "cor": (232, 36, 46), "pop": (255, 120, 0), "sol": (255, 212, 0), "noite": (30, 18, 24), "fundo": ((240, 60, 40), (128, 16, 64))},
    {"nome": "serra", "cor": (36, 160, 84), "pop": (255, 140, 0), "sol": (255, 214, 0), "noite": (14, 40, 30), "fundo": ((70, 196, 90), (0, 116, 112))},
]


def tema_do_post(post_id):
    m = re.match(r"(\d+)", post_id or "")
    n = int(m.group(1)) if m else sum(map(ord, post_id or ""))
    return TEMAS[n % len(TEMAS)]


# ---------------------------------------------------------------- fontes
FONTES = {
    "titulo": "Poppins-ExtraBold.ttf",
    "forte": "Poppins-Bold.ttf",
    "semi": "Poppins-SemiBold.ttf",
    "texto": "Poppins-Medium.ttf",
}


def garantir_fontes():
    for n in FONTES.values():
        if not (FONTS / n).exists():
            sys.exit(f"Fonte ausente: fonts/{n}")


def fonte(tipo, tamanho):
    return ImageFont.truetype(str(FONTS / FONTES[tipo]), tamanho)


# ---------------------------------------------------------------- fotos
def limpar_html(s):
    s = re.sub(r"<[^>]+>", "", s or "")
    return html.unescape(s).strip()


BLOQUEIO = ("moto guzzi", "guzzi", "studio", "museum", "museo", "exhibition", "salon", "eicma", "map", "karte", "mapa", "logo", "1900", "1910", "1920", "1930", "1940", "1950")


def colorido(img):
    """Métrica de colorfulness (Hasler & Süsstrunk)."""
    import statistics
    pequeno = img.resize((80, 80))
    rg, yb = [], []
    for r, g, b in pequeno.getdata():
        rg.append(r - g)
        yb.append(0.5 * (r + g) - b)
    sd = (statistics.pstdev(rg) ** 2 + statistics.pstdev(yb) ** 2) ** 0.5
    mu = (statistics.mean(rg) ** 2 + statistics.mean(yb) ** 2) ** 0.5
    return sd + 0.3 * mu


def sepia(img):
    """Foto antiga tonalizada: quase tudo num único tom quente."""
    import math
    hs = [h for h, sat, v in img.resize((80, 80)).convert("HSV").getdata() if sat > 40 and v > 40]
    if len(hs) < 400:
        return False
    c = sum(math.cos(h / 255 * 2 * math.pi) for h in hs) / len(hs)
    s_ = sum(math.sin(h / 255 * 2 * math.pi) for h in hs) / len(hs)
    espalhamento = 1 - math.hypot(c, s_)
    media = (math.degrees(math.atan2(s_, c)) % 360)
    return espalhamento < 0.03 and media < 60


def buscar_wikimedia(termo, usadas):
    params = {
        "action": "query", "format": "json", "generator": "search",
        "gsrsearch": f"{termo} filetype:bitmap", "gsrnamespace": 6, "gsrlimit": 15,
        "prop": "imageinfo", "iiprop": "url|size|extmetadata|mime", "iiurlwidth": 1600,
    }
    r = requests.get("https://commons.wikimedia.org/w/api.php", params=params, headers=UA, timeout=60)
    r.raise_for_status()
    paginas = sorted(r.json().get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 99))
    for p in paginas:
        info = (p.get("imageinfo") or [{}])[0]
        if info.get("mime") not in ("image/jpeg", "image/png"):
            continue
        if info.get("width", 0) < 1200 or p["title"] in usadas:
            continue
        meta = info.get("extmetadata", {})
        autor = limpar_html(meta.get("Artist", {}).get("value", "")) or "autor desconhecido"
        licenca = limpar_html(meta.get("LicenseShortName", {}).get("value", "")) or "licença livre"
        titulo_arq = p["title"].lower()
        if any(b in titulo_arq for b in BLOQUEIO):
            continue
        img = requests.get(info.get("thumburl") or info["url"], headers=UA, timeout=120)
        img.raise_for_status()
        foto = Image.open(BytesIO(img.content)).convert("RGB")
        if colorido(foto) < 15 or sepia(foto):  # descarta preto e branco / sépia / foto antiga
            continue
        usadas.add(p["title"])
        return foto, f"{autor[:60]} ({licenca}, Wikimedia Commons)"
    return None, None


# Bancos de fotos gratuitos (opcionais): só entram se a chave estiver nos segredos.
GENERICAS = {"serra", "estrada", "rota", "ruta", "road", "pass", "passo", "parque", "nacional", "brasil",
             "brazil", "minas", "gerais", "roteiro", "motorcycle", "motorcyclist", "dica", "costa", "cidade"}


def _normal(t):
    import unicodedata
    t = unicodedata.normalize("NFKD", t.lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def _relevante(termo, descricao):
    """A foto do banco precisa citar o lugar: evita foto genérica vendida como o destino."""
    desc = _normal(descricao)
    palavras = [w for w in re.findall(r"[a-z]+", _normal(termo)) if len(w) >= 4 and w not in GENERICAS]
    if not palavras:
        return False
    if not any(w in desc for w in palavras):
        return False
    if "motorcycl" in _normal(termo) and not any(m in desc for m in ("motorcycl", "motorbike", "biker", "moto")):
        return False
    return True


def _baixar(url):
    r = requests.get(url, headers=UA, timeout=120)
    r.raise_for_status()
    return Image.open(BytesIO(r.content)).convert("RGB")


def buscar_pexels(termo, usadas):
    chave = os.environ.get("PEXELS_API_KEY")
    if not chave:
        return None, None
    try:
        r = requests.get("https://api.pexels.com/v1/search", headers={"Authorization": chave, **UA}, timeout=60,
                         params={"query": termo, "per_page": 30, "orientation": "portrait"})
        r.raise_for_status()
        for f in r.json().get("photos", []):
            ident = f"pexels:{f['id']}"
            if ident in usadas or f.get("width", 0) < 1080:
                continue
            if not _relevante(termo, f"{f.get('alt', '')} {f.get('url', '')}"):
                continue
            foto = _baixar(f["src"].get("large2x") or f["src"]["original"])
            usadas.add(ident)
            return foto, f"{f.get('photographer', 'autor')[:60]} (Pexels)"
    except Exception as e:
        print("Pexels falhou:", e)
    return None, None


def buscar_pixabay(termo, usadas):
    chave = os.environ.get("PIXABAY_API_KEY")
    if not chave:
        return None, None
    try:
        r = requests.get("https://pixabay.com/api/", headers=UA, timeout=60,
                         params={"key": chave, "q": termo[:100], "image_type": "photo", "per_page": 30,
                                 "safesearch": "true", "min_width": 1080})
        r.raise_for_status()
        for f in r.json().get("hits", []):
            ident = f"pixabay:{f['id']}"
            if ident in usadas:
                continue
            if not _relevante(termo, f"{f.get('tags', '')} {f.get('pageURL', '')}"):
                continue
            foto = _baixar(f["largeImageURL"])
            usadas.add(ident)
            return foto, f"{f.get('user', 'autor')[:60]} (Pixabay)"
    except Exception as e:
        print("Pixabay falhou:", e)
    return None, None


def buscar_foto(termo, usadas):
    """Tenta Pexels, depois Pixabay, depois Wikimedia Commons."""
    for fonte_fotos in (buscar_pexels, buscar_pixabay, buscar_wikimedia):
        foto, cred = fonte_fotos(termo, usadas)
        if foto is not None:
            return foto, cred
    return None, None


def cobrir(img):
    escala = max(W / img.width, H / img.height)
    img = img.resize((int(img.width * escala) + 1, int(img.height * escala) + 1), Image.LANCZOS)
    x = (img.width - W) // 2
    y = (img.height - H) // 2
    return img.crop((x, y, x + W, y + H))


# ---------------------------------------------------------------- desenho
def quebrar(draw, texto, f, largura):
    linhas = []
    for par in texto.split("\n"):
        palavras, atual = par.split(), ""
        for p in palavras:
            teste = (atual + " " + p).strip()
            if draw.textlength(teste, font=f) <= largura:
                atual = teste
            else:
                if atual:
                    linhas.append(atual)
                atual = p
        linhas.append(atual)
    return linhas


def realcar(img):
    """Deixa a foto mais viva: cor, contraste e nitidez."""
    img = ImageEnhance.Color(img).enhance(1.32)
    img = ImageEnhance.Contrast(img).enhance(1.08)
    img = ImageEnhance.Brightness(img).enhance(1.04)
    return img.filter(ImageFilter.UnsharpMask(radius=2, percent=60, threshold=3))


def degrade_vertical(cor, alturas, alfas):
    """Camada RGBA com um degradê da cor nas faixas pedidas."""
    camada = Image.new("RGBA", (W, H), cor + (0,))
    mascara = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(mascara)
    (y0, y1), (a0, a1) = alturas, alfas
    for y in range(y0, y1):
        t = (y - y0) / max(1, y1 - y0)
        d.line([(0, y), (W, y)], fill=int(a0 + (a1 - a0) * t ** 1.4))
    if y1 < H:
        d.rectangle([0, y1, W, H], fill=a1)
    camada.putalpha(mascara)
    return camada


def fundo_gradiente(c1, c2):
    """Degradê diagonal entre duas cores."""
    pw, ph = 54, 68
    g = Image.new("L", (pw, ph))
    g.putdata([int(255 * (0.55 * x / (pw - 1) + 0.45 * y / (ph - 1))) for y in range(ph) for x in range(pw)])
    g = g.resize((W, H), Image.BICUBIC)
    return Image.composite(Image.new("RGB", (W, H), c2), Image.new("RGB", (W, H), c1), g)


def sombra(img, caixa, raio, deslocamento=10, desfoque=18, alfa=110):
    camada = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    x0, y0, x1, y1 = caixa
    ImageDraw.Draw(camada).rounded_rectangle(
        [x0, y0 + deslocamento, x1, y1 + deslocamento], radius=raio, fill=(0, 0, 0, alfa))
    return Image.alpha_composite(img, camada.filter(ImageFilter.GaussianBlur(desfoque)))


def logo_redondo(tamanho, borda=0, cor_borda=BRANCO):
    arq = ROOT / "assets" / "logo.jpg"
    if not arq.exists():
        return None
    total = tamanho + 2 * borda
    lg = Image.open(arq).convert("RGB").resize((tamanho, tamanho), Image.LANCZOS)
    out = Image.new("RGBA", (total, total), (0, 0, 0, 0))
    d = ImageDraw.Draw(out)
    if borda:
        d.ellipse([0, 0, total - 1, total - 1], fill=cor_borda + (255,))
    mask = Image.new("L", (tamanho, tamanho), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, tamanho - 1, tamanho - 1], fill=255)
    out.paste(lg, (borda, borda), mask)
    return out


def cabecalho(img, n, total, tema):
    """Selo do perfil à esquerda e barrinhas de progresso à direita (estilo stories)."""
    d = ImageDraw.Draw(img)
    f = fonte("forte", 26)
    texto = "ALFORJE ABERTO"
    lt = d.textlength(texto, font=f)
    x0, y0, alt = 48, 46, 60
    caixa = [x0, y0, x0 + 64 + lt + 26, y0 + alt]
    img = sombra(img, caixa, alt // 2, 4, 10, 70)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(caixa, radius=alt // 2, fill=BRANCO + (245,))
    lg = logo_redondo(48)
    if lg:
        img.alpha_composite(lg, (x0 + 6, y0 + 6))
    else:
        d.ellipse([x0 + 8, y0 + 8, x0 + 52, y0 + 52], fill=tema["cor"])
    d.text((x0 + 64, y0 + alt / 2), texto, font=f, fill=tema["noite"], anchor="lm")
    # progresso
    seg, esp = 34, 8
    xf = W - 48
    xi = xf - total * seg - (total - 1) * esp
    yb = y0 + alt / 2
    for i in range(total):
        xa = xi + i * (seg + esp)
        cor = BRANCO + (255,) if i < n - 1 else BRANCO + (95,)
        if i == n - 1:
            cor = tema["sol"] + (255,)
        d.rounded_rectangle([xa, yb - 5, xa + seg, yb + 5], radius=5, fill=cor)
    return img


def etiquetas_titulo(linhas, f, cor_fundo, cor_texto, angulo=2.2):
    """Cada linha do título vira uma 'fita adesiva' colorida, levemente inclinada."""
    pad_x, pad_y, entre = 26, 10, 10
    medidor = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    alt_linha = f.getbbox("ÁGjy")[3] - f.getbbox("ÁGjy")[1]
    larg = max(medidor.textlength(l, font=f) for l in linhas) + 2 * pad_x
    altura = len(linhas) * (alt_linha + 2 * pad_y + entre)
    camada = Image.new("RGBA", (int(larg) + 40, int(altura) + 40), (0, 0, 0, 0))
    d = ImageDraw.Draw(camada)
    y = 20
    for l in linhas:
        lw = d.textlength(l, font=f) + 2 * pad_x
        d.rounded_rectangle([20, y, 20 + lw, y + alt_linha + 2 * pad_y], radius=16, fill=cor_fundo + (255,))
        d.text((20 + pad_x, y + pad_y + alt_linha / 2), l, font=f, fill=cor_texto, anchor="lm")
        y += alt_linha + 2 * pad_y + entre
    sombra_c = Image.new("RGBA", camada.size, (0, 0, 0, 0))
    sombra_c.putalpha(camada.getchannel("A").point(lambda a: int(a * 0.35)))
    sombra_c = sombra_c.filter(ImageFilter.GaussianBlur(10))
    final = Image.new("RGBA", (camada.width + 12, camada.height + 12), (0, 0, 0, 0))
    final.alpha_composite(sombra_c, (8, 10))
    final.alpha_composite(camada, (0, 0))
    return final.rotate(angulo, resample=Image.BICUBIC, expand=True)


def pilula(d, xy, texto, f, fundo, cor_texto, pad=(24, 12), icone_pin=False):
    x, y = xy
    lt = d.textlength(texto, font=f)
    alt = f.size + 2 * pad[1]
    extra = 34 if icone_pin else 0
    d.rounded_rectangle([x, y, x + lt + 2 * pad[0] + extra, y + alt], radius=alt // 2, fill=fundo)
    if icone_pin:
        cx, cy = x + pad[0] + 10, y + alt / 2 - 4
        d.ellipse([cx - 11, cy - 11, cx + 11, cy + 11], fill=cor_texto)
        d.polygon([(cx - 9, cy + 5), (cx + 9, cy + 5), (cx, cy + 20)], fill=cor_texto)
        d.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=fundo)
    d.text((x + pad[0] + extra, y + alt / 2), texto, font=f, fill=cor_texto, anchor="lm")
    return x + lt + 2 * pad[0] + extra, y + alt


def slide_foto(foto, titulo, texto, n, total, tema, capa=False, local=None):
    img = realcar(cobrir(foto)).convert("RGBA")
    img = Image.alpha_composite(img, degrade_vertical((0, 0, 0), (0, 170), (95, 0)))
    img = Image.alpha_composite(img, degrade_vertical(tema["noite"], (int(H * (0.50 if capa else 0.58)), H), (0, 150)))
    img = cabecalho(img, n, total, tema)
    d = ImageDraw.Draw(img)

    margem = 52
    ft = fonte("titulo", 92 if capa else 66)
    fx = fonte("texto", 35 if capa else 33)
    l_tit = quebrar(d, titulo.upper(), ft, W - 2 * margem - 90)
    # cartão branco com o texto
    pad = 38
    l_txt = quebrar(d, texto, fx, W - 2 * margem - 2 * pad) if texto else []
    passo = int(fx.size * 1.45)
    alt_cartao = (len(l_txt) * passo + 2 * pad - 8) if l_txt else 0
    y_cartao = H - margem - alt_cartao
    if l_txt:
        caixa = [margem, y_cartao, W - margem, H - margem]
        img = sombra(img, caixa, 34)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle(caixa, radius=34, fill=BRANCO + (248,))
        d.rounded_rectangle([margem, y_cartao, margem + 22, H - margem], radius=11, fill=(38, 38, 44))
        for yy in range(int(y_cartao) + 16, H - margem - 24, 40):
            d.rounded_rectangle([margem + 8, yy, margem + 14, yy + 22], radius=3, fill=tema["sol"])
        y = y_cartao + pad
        for l in l_txt:
            d.text((margem + pad + 6, y), l, font=fx, fill=tema["noite"])
            y += passo
    # título em etiquetas, sobrepondo a borda do cartão
    cor_fita = tema["cor"]
    etq = etiquetas_titulo(l_tit, ft, cor_fita, BRANCO, angulo=2.2 if capa else 1.6)
    y_tit = (y_cartao if l_txt else H - margem) - etq.height + 34
    img.alpha_composite(etq, (margem - 26, y_tit))
    d = ImageDraw.Draw(img)
    if local:
        fl = fonte("forte", 30)
        pilula(d, (margem, y_tit - 64), local.upper(), fl, tema["sol"], tema["noite"], pad=(22, 10), icone_pin=True)
    if capa:
        fa = fonte("forte", 26)
        rot = "ARRASTA"
        lt = d.textlength(rot, font=fa) + 40
        x0 = W - margem - lt - 48
        x1, y1 = pilula(d, (x0, y_tit - 64), rot + "      ", fa, BRANCO, tema["noite"], pad=(24, 12))
        ym, xs = (y_tit - 64 + y1) / 2, x1 - 58
        d.line([(xs, ym), (xs + 30, ym)], fill=tema["cor"], width=6)
        d.polygon([(xs + 22, ym - 12), (xs + 38, ym), (xs + 22, ym + 12)], fill=tema["cor"])
    return img.convert("RGB")


def estrada(img, tema):
    """Estrada sinuosa saindo do pé do slide rumo ao logo, com faixa amarela tracejada."""
    import math
    camada = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(camada)
    passos, topo = 80, 960
    esq, dir_, centro = [], [], []
    for i in range(passos + 1):
        t = i / passos
        y = H + 40 - t * (H + 40 - topo)
        x = W / 2 + 120 * math.sin(t * 3.4) * (1 - t) ** 0.6
        meia = 620 * (1 - t) ** 1.1 + 30
        esq.append((x - meia, y)); dir_.append((x + meia, y)); centro.append((x, y, meia, t))
    d.polygon(esq + dir_[::-1], fill=(34, 34, 40, 236))
    for borda in (esq, dir_):
        d.line(borda, fill=BRANCO + (200,), width=7, joint="curve")
    for i in range(0, passos - 2, 4):
        x0, y0, m0, t0 = centro[i]
        x1, y1, _, _ = centro[i + 2]
        d.line([(x0, y0), (x1, y1)], fill=tema["sol"] + (255,), width=max(3, int(16 * (1 - t0))))
    return Image.alpha_composite(img, camada)


def slide_final(titulo, texto, n, total, tema, semente=0):
    img = fundo_gradiente(*tema["fundo"]).convert("RGBA")
    deco = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dd = ImageDraw.Draw(deco)
    dd.ellipse([-260, -200, 420, 480], fill=BRANCO + (30,))
    dd.ellipse([700, 900, 1400, 1600], fill=BRANCO + (40,))
    dd.ellipse([760, -120, 1180, 300], fill=BRANCO + (28,))
    img = Image.alpha_composite(img, deco)
    # raios de sol atrás do logo
    raios = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dr = ImageDraw.Draw(raios)
    import math
    cx, cy = W // 2, 400
    for i in range(24):
        a0 = math.radians(i * 15)
        a1 = math.radians(i * 15 + 6)
        dr.polygon([(cx, cy), (cx + 900 * math.cos(a0), cy + 900 * math.sin(a0)),
                    (cx + 900 * math.cos(a1), cy + 900 * math.sin(a1))], fill=BRANCO + (18,))
    img = Image.alpha_composite(img, raios)
    img = estrada(img, tema)
    img = cabecalho(img, n, total, tema)
    d = ImageDraw.Draw(img)
    lg = logo_redondo(400, borda=14, cor_borda=BRANCO)
    if lg:
        img = sombra(img, [cx - 214, cy - 214, cx + 214, cy + 214], 214, 14, 24, 90)
        img.alpha_composite(lg, (cx - lg.width // 2, cy - lg.height // 2))
        d = ImageDraw.Draw(img)
    # título e texto
    ft = fonte("titulo", 84)
    fx = fonte("texto", 36)
    y = 650
    for l in quebrar(d, titulo.upper(), ft, W - 140):
        d.text((W / 2 + 5, y + 6), l, font=ft, fill=(0, 0, 0), anchor="mt")
        d.text((W / 2, y), l, font=ft, fill=BRANCO, anchor="mt")
        y += int(ft.size * 1.12)
    y += 22
    for l in quebrar(d, texto, fx, W - 200):
        d.text((W / 2 + 2, y + 3), l, font=fx, fill=(0, 0, 0), anchor="mt")
        d.text((W / 2, y), l, font=fx, fill=BRANCO, anchor="mt")
        y += int(fx.size * 1.45)
    # chamadas
    fb = fonte("forte", 30)
    botoes = ["SALVA PRO ROLÊ", "MARCA TEU PARCEIRO"]
    larguras = [d.textlength(b, font=fb) + 56 for b in botoes]
    x = (W - sum(larguras) - 20) / 2
    yb = max(y + 40, 1070)
    for b, lw in zip(botoes, larguras):
        pilula(d, (x, yb), b, fb, BRANCO, tema["noite"], pad=(28, 14))
        x += lw + 20
    fs = fonte("titulo", 40)
    rod = "SEGUE @ALFORJEABERTO"
    lt = d.textlength(rod, font=fs)
    pilula(d, ((W - lt - 64) / 2, yb + 96), rod, fs, tema["sol"], tema["noite"], pad=(32, 14))
    return img.convert("RGB")


# ---------------------------------------------------------------- git
def git(*args):
    subprocess.run(["git", *args], cwd=ROOT, check=True)


def commit_push(msg):
    git("add", "-A")
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT).returncode == 0:
        return
    git("commit", "-m", msg)
    git("push")


# ---------------------------------------------------------------- instagram
def api(metodo, caminho, **params):
    r = requests.request(metodo, f"{GRAPH}/{caminho}", params=params, timeout=120)
    dados = r.json()
    if "error" in dados:
        erro = dados["error"]
        if erro.get("code") == 190:
            sys.exit("TOKEN VENCIDO OU INVÁLIDO: gere um novo token no Graph API Explorer e atualize o segredo IG_USER_TOKEN.")
        raise RuntimeError(f"Erro da API: {erro}")
    return dados


def conta_instagram(token_usuario):
    dados = api("GET", "me/accounts", fields="name,access_token,instagram_business_account{id,username}", access_token=token_usuario)
    for pag in dados.get("data", []):
        ig = pag.get("instagram_business_account")
        if ig:
            print(f"Página: {pag['name']} -> @{ig.get('username')}")
            return ig["id"], pag["access_token"]
    sys.exit("Nenhuma Página com Instagram profissional ligado foi encontrada para este token.")


def esperar(container, token):
    for _ in range(30):
        st = api("GET", container, fields="status_code", access_token=token).get("status_code")
        if st == "FINISHED":
            return
        if st == "ERROR":
            raise RuntimeError(f"Container {container} falhou")
        time.sleep(5)
    raise RuntimeError("Tempo esgotado esperando o Instagram processar a mídia")


def publicar(urls, legenda, token_usuario):
    ig_id, token = conta_instagram(token_usuario)
    filhos = []
    for u in urls:
        c = api("POST", f"{ig_id}/media", image_url=u, is_carousel_item="true", access_token=token)["id"]
        esperar(c, token)
        filhos.append(c)
    car = api("POST", f"{ig_id}/media", media_type="CAROUSEL", children=",".join(filhos), caption=legenda, access_token=token)["id"]
    esperar(car, token)
    pub = api("POST", f"{ig_id}/media_publish", creation_id=car, access_token=token)
    print("Publicado! ID:", pub["id"])
    return pub["id"]


# ---------------------------------------------------------------- principal
def main():
    dry = os.environ.get("DRY_RUN") == "1"
    hoje = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 3 * 3600))
    if not dry and os.environ.get("FORCAR") != "1":
        for f in PUBLICADOS.glob("*.json"):
            pub = json.loads(f.read_text(encoding="utf-8")).get("publicado_em", "")
            if pub:
                t = time.mktime(time.strptime(pub, "%Y-%m-%d %H:%M UTC")) - time.timezone - 3 * 3600
                if time.strftime("%Y-%m-%d", time.gmtime(t)) == hoje:
                    print("Já saiu post hoje. Nada a fazer.")
                    return
    arquivos = sorted(FILA.glob("*.json"))
    if not arquivos:
        sys.exit("Fila vazia: nenhum post para publicar.")
    arq = arquivos[0]
    post = json.loads(arq.read_text(encoding="utf-8"))
    print("Post:", post["titulo"])

    garantir_fontes()
    pasta = MEDIA / post["id"]
    pasta.mkdir(parents=True, exist_ok=True)
    tema = tema_do_post(post["id"])
    usadas, creditos, foto_capa = set(), [], None
    slides = post["slides"]
    total = len(slides) + 1
    for i, s in enumerate(slides, 1):
        foto, cred = None, None
        # capa e slides ímpares: tenta primeiro uma foto com moto no lugar
        if i == 1 or s.get("moto"):
            for termo in (f"{s['foto']} motorcycle", f"{post['titulo']} motorcycle", f"{post['titulo']} motorcyclist"):
                foto, cred = buscar_foto(termo, usadas)
                if foto is not None:
                    break
        if foto is None:
            foto, cred = buscar_foto(s["foto"], usadas)
        if foto is None:
            foto, cred = buscar_foto(post["titulo"], usadas)
        if foto is None and post.get("local"):
            foto, cred = buscar_foto(post["titulo"] + " " + post["local"].split(",")[0], usadas)
        if foto is None and foto_capa:
            foto, cred = foto_capa, None
        if foto is None:
            sys.exit(f"Nenhuma foto encontrada para: {s['foto']}")
        foto_capa = foto_capa or foto
        if cred and cred not in creditos:
            creditos.append(cred)
        img = slide_foto(foto, s["titulo"], s.get("texto", ""), i, total, tema, capa=(i == 1), local=post.get("local") if i == 1 else None)
        img.save(pasta / f"{i:02d}.jpg", "JPEG", quality=90)
    fim = post["fechamento"]
    slide_final(fim["titulo"], fim["texto"], total, total, tema, semente=post["id"]).save(pasta / f"{total:02d}.jpg", "JPEG", quality=90)

    legenda = post["legenda"].strip()
    if creditos:
        legenda += "\n\n📸 Fotos: " + "; ".join(creditos)
    legenda += "\n\n🤖 Post criado por IA\n\n" + post["hashtags"].strip()
    (pasta / "legenda.txt").write_text(legenda, encoding="utf-8")

    if dry:
        print("DRY_RUN: imagens geradas em", pasta)
        commit_push(f"Prévia: {post['titulo']}")
        return

    commit_push(f"Mídia: {post['titulo']}")
    time.sleep(20)
    urls = [f"{REPO_RAW}/media/{post['id']}/{i:02d}.jpg" for i in range(1, total + 1)]
    media_id = publicar(urls, legenda, os.environ["IG_USER_TOKEN"])

    PUBLICADOS.mkdir(parents=True, exist_ok=True)
    post["publicado_em"] = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    post["media_id"] = media_id
    (PUBLICADOS / arq.name).write_text(json.dumps(post, ensure_ascii=False, indent=2), encoding="utf-8")
    arq.unlink()
    commit_push(f"Publicado: {post['titulo']}")


if __name__ == "__main__":
    main()
