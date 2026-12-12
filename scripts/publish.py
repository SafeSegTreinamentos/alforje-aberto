"""Alforje Aberto — publicador automático.

Modos (variável MODO):
  carrossel (padrão)  pega o próximo post da fila, monta o carrossel 1080x1350
                      (fotos + ficha técnica + mapa da rota + fechamento),
                      publica no feed, solta um Story avisando e prepara o Reel.
  reel                publica o Reel do último carrossel que ainda não virou Reel.
  metricas            só atualiza dados/metricas.json e dados/METRICAS.md.

Variáveis de ambiente:
  IG_USER_TOKEN      token de usuário (Facebook Login) com instagram_content_publish
  DRY_RUN=1          só monta as imagens/vídeo, não publica
  FORCAR=1           ignora a trava de um post por dia e a janela de horário
  PEXELS_API_KEY / PIXABAY_API_KEY   opcionais, fotos melhores
"""
import html
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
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
DADOS = ROOT / "dados"
MUSICAS = ROOT / "assets" / "musicas"
REPO_RAW = "https://raw.githubusercontent.com/SafeSegTreinamentos/alforje-aberto/main"
GRAPH = "https://graph.facebook.com/v25.0"
RUPLOAD = "https://rupload.facebook.com/ig-api-upload/v25.0"
UA = {"User-Agent": "AlforjeAbertoBot/2.0 (https://github.com/SafeSegTreinamentos/alforje-aberto)"}

# Janelas de publicação (hora de Brasília). Os crons do GitHub chegam a atrasar
# 7-14 h; sem isto o post saía de madrugada, quando ninguém vê.
JANELA = {"carrossel": (10, 21), "reel": (16, 23)}
MAX_HASHTAGS = 5  # limite atual do Instagram

W, H = 1080, 1350
BRANCO = (255, 255, 255)


def usar_formato(w, h):
    global W, H
    W, H = w, h


# Paletas vibrantes: cada post usa uma, em rodízio pelo número do post.
TEMAS = [
    {"nome": "por-do-sol", "cor": (255, 88, 30), "pop": (230, 36, 90), "sol": (255, 204, 0), "noite": (44, 16, 30), "fundo": ((255, 146, 28), (214, 34, 84))},
    {"nome": "litoral", "cor": (0, 168, 160), "pop": (255, 94, 98), "sol": (255, 212, 0), "noite": (6, 38, 58), "fundo": ((0, 196, 172), (0, 104, 196))},
    {"nome": "pista", "cor": (232, 36, 46), "pop": (255, 120, 0), "sol": (255, 212, 0), "noite": (30, 18, 24), "fundo": ((240, 60, 40), (128, 16, 64))},
    {"nome": "serra", "cor": (36, 160, 84), "pop": (255, 140, 0), "sol": (255, 214, 0), "noite": (14, 40, 30), "fundo": ((70, 196, 90), (0, 116, 112))},
]


def numero_post(post_id):
    m = re.match(r"(\d+)", post_id or "")
    return int(m.group(1)) if m else sum(map(ord, post_id or ""))


def tema_do_post(post_id):
    return TEMAS[numero_post(post_id) % len(TEMAS)]


def hora_brasilia():
    return time.gmtime(time.time() - 3 * 3600)


# ---------------------------------------------------------------- fontes
FONTES = {
    "titulo": "Poppins-ExtraBold.ttf",
    "forte": "Poppins-Bold.ttf",
    "semi": "Poppins-SemiBold.ttf",
    "texto": "Poppins-Medium.ttf",
    "condensada": "Oswald-Bold.ttf",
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


BLOQUEIO = ("moto guzzi", "guzzi", "studio", "museum", "museo", "exhibition", "salon", "eicma", "map", "karte", "mapa",
            "logo", "1900", "1910", "1920", "1930", "1940", "1950", "diagram", "plan", "sign", "placa", "drawing")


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
    hs = [h for h, sat, v in img.resize((80, 80)).convert("HSV").getdata() if sat > 40 and v > 40]
    if len(hs) < 400:
        return False
    c = sum(math.cos(h / 255 * 2 * math.pi) for h in hs) / len(hs)
    s_ = sum(math.sin(h / 255 * 2 * math.pi) for h in hs) / len(hs)
    espalhamento = 1 - math.hypot(c, s_)
    media = (math.degrees(math.atan2(s_, c)) % 360)
    return espalhamento < 0.03 and media < 60


def nota_foto(img):
    """Quanto maior, melhor: cor viva, contraste e luz razoável."""
    cinza = img.convert("L").resize((80, 80))
    import statistics
    px = list(cinza.getdata())
    brilho, contraste = statistics.mean(px), statistics.pstdev(px)
    penal = abs(brilho - 125) * 0.25
    return colorido(img) + contraste * 0.6 - penal


def _wikimedia_busca(consulta, usadas, limite=4):
    params = {
        "action": "query", "format": "json", "generator": "search",
        "gsrsearch": consulta, "gsrnamespace": 6, "gsrlimit": 20,
        "prop": "imageinfo", "iiprop": "url|size|extmetadata|mime", "iiurlwidth": 1600,
    }
    r = requests.get("https://commons.wikimedia.org/w/api.php", params=params, headers=UA, timeout=60)
    r.raise_for_status()
    paginas = sorted(r.json().get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 99))
    candidatas = []
    for p in paginas:
        if len(candidatas) >= limite:
            break
        info = (p.get("imageinfo") or [{}])[0]
        if info.get("mime") not in ("image/jpeg", "image/png"):
            continue
        if info.get("width", 0) < 1200 or p["title"] in usadas:
            continue
        if any(b in p["title"].lower() for b in BLOQUEIO):
            continue
        meta = info.get("extmetadata", {})
        autor = limpar_html(meta.get("Artist", {}).get("value", "")) or "autor desconhecido"
        licenca = limpar_html(meta.get("LicenseShortName", {}).get("value", "")) or "licença livre"
        try:
            foto = _baixar(info.get("thumburl") or info["url"])
        except Exception:
            continue
        if colorido(foto) < 15 or sepia(foto):  # descarta preto e branco / sépia / foto antiga
            continue
        candidatas.append((nota_foto(foto), p["title"], foto, f"{autor[:60]} ({licenca}, Wikimedia Commons)"))
    return candidatas


def buscar_wikimedia(termo, usadas):
    """Prefere as 'Quality images' do Commons; escolhe a melhor entre algumas candidatas."""
    for consulta in (f"{termo} incategory:Quality_images", f"{termo} filetype:bitmap"):
        try:
            cands = _wikimedia_busca(consulta, usadas)
        except Exception as e:
            print("Wikimedia falhou:", e)
            cands = []
        if cands:
            nota, titulo, foto, cred = max(cands, key=lambda c: c[0])
            usadas.add(titulo)
            return foto, cred
    return None, None


# Bancos de fotos gratuitos (opcionais): só entram se a chave estiver nos segredos.
GENERICAS = {"serra", "estrada", "rota", "ruta", "road", "pass", "passo", "parque", "nacional", "brasil",
             "brazil", "minas", "gerais", "roteiro", "motorcycle", "motorcyclist", "dica", "costa", "cidade"}


def _normal(t):
    import unicodedata
    t = unicodedata.normalize("NFKD", t.lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def _relevante(termo, descricao, generico=False):
    """A foto do banco precisa citar o lugar: evita foto genérica vendida como o destino."""
    desc = _normal(descricao)
    if "motorcycl" in _normal(termo) and not any(m in desc for m in ("motorcycl", "motorbike", "biker", "moto")):
        return False
    if generico:
        return True
    palavras = [w for w in re.findall(r"[a-z]+", _normal(termo)) if len(w) >= 4 and w not in GENERICAS]
    if not palavras:
        return False
    return any(w in desc for w in palavras)


def _baixar(url):
    r = requests.get(url, headers=UA, timeout=120)
    r.raise_for_status()
    return Image.open(BytesIO(r.content)).convert("RGB")


def buscar_pexels(termo, usadas, generico=False):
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
            if not _relevante(termo, f"{f.get('alt', '')} {f.get('url', '')}", generico):
                continue
            foto = _baixar(f["src"].get("large2x") or f["src"]["original"])
            usadas.add(ident)
            return foto, f"{f.get('photographer', 'autor')[:60]} (Pexels)"
    except Exception as e:
        print("Pexels falhou:", e)
    return None, None


def buscar_pixabay(termo, usadas, generico=False):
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
            if not _relevante(termo, f"{f.get('tags', '')} {f.get('pageURL', '')}", generico):
                continue
            foto = _baixar(f["largeImageURL"])
            usadas.add(ident)
            return foto, f"{f.get('user', 'autor')[:60]} (Pixabay)"
    except Exception as e:
        print("Pixabay falhou:", e)
    return None, None


def buscar_foto(termo, usadas, generico=False):
    """Tenta Pexels, depois Pixabay, depois Wikimedia Commons.

    generico=True (posts de dica): aceita foto de banco que não cite um lugar.
    """
    for fonte_fotos in (buscar_pexels, buscar_pixabay):
        foto, cred = fonte_fotos(termo, usadas, generico)
        if foto is not None:
            return foto, cred
    return buscar_wikimedia(termo, usadas)


def cobrir(img, w=None, h=None):
    w, h = w or W, h or H
    escala = max(w / img.width, h / img.height)
    img = img.resize((int(img.width * escala) + 1, int(img.height * escala) + 1), Image.LANCZOS)
    x = (img.width - w) // 2
    y = (img.height - h) // 2
    return img.crop((x, y, x + w, y + h))


# ---------------------------------------------------------------- desenho
GLIFOS = str.maketrans({"→": "›", "↔": "–", "⇄": "–"})  # as fontes não têm setas


def quebrar(draw, texto, f, largura):
    texto = (texto or "").translate(GLIFOS)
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
    img = ImageEnhance.Color(img).enhance(1.28)
    img = ImageEnhance.Contrast(img).enhance(1.08)
    img = ImageEnhance.Brightness(img).enhance(1.03)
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


def cabecalho(img, n, total, tema, y0=46):
    """Selo do perfil à esquerda e barrinhas de progresso à direita (estilo stories)."""
    d = ImageDraw.Draw(img)
    f = fonte("forte", 26)
    texto = "ALFORJE ABERTO"
    lt = d.textlength(texto, font=f)
    x0, alt = 48, 60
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
    if total:
        seg, esp = (34, 8) if total <= 7 else (24, 7)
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


def faixa_gancho(img, texto, tema, y):
    """Gancho da capa: faixa preta com texto amarelo, estilo placa de estrada."""
    d = ImageDraw.Draw(img)
    f = fonte("condensada", 46)
    linhas = quebrar(d, texto.upper(), f, W - 2 * 52 - 60)
    alt_l = int(f.size * 1.18)
    alt = len(linhas) * alt_l + 30
    larg = max(d.textlength(l, font=f) for l in linhas) + 60
    caixa = [52, y, 52 + larg, y + alt]
    img = sombra(img, caixa, 14, 6, 12, 90)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(caixa, radius=14, fill=(20, 20, 24, 240))
    d.rounded_rectangle([52, y, 52 + 12, y + alt], radius=6, fill=tema["sol"])
    yy = y + 15
    for l in linhas:
        d.text((52 + 34, yy), l, font=f, fill=tema["sol"])
        yy += alt_l
    return img, alt


def slide_foto(foto, titulo, texto, n, total, tema, capa=False, local=None, gancho=None, margem_baixo=52, topo=46):
    img = realcar(cobrir(foto)).convert("RGBA")
    img = Image.alpha_composite(img, degrade_vertical((0, 0, 0), (0, topo + 124), (95, 0)))
    img = Image.alpha_composite(img, degrade_vertical(tema["noite"], (int(H * (0.50 if capa else 0.58)), H), (0, 150)))
    img = cabecalho(img, n, total, tema, y0=topo)
    if capa and gancho:
        img, _ = faixa_gancho(img, gancho, tema, topo + 96)
    d = ImageDraw.Draw(img)

    margem = 52
    ft = fonte("titulo", 92 if capa else 66)
    fx = fonte("texto", 35 if capa else 33)
    l_tit = quebrar(d, titulo.upper(), ft, W - 2 * margem - 90)
    if capa and len(l_tit) > 3:
        ft = fonte("titulo", 76)
        l_tit = quebrar(d, titulo.upper(), ft, W - 2 * margem - 90)
    pad = 38
    l_txt = quebrar(d, texto, fx, W - 2 * margem - 2 * pad) if texto else []
    passo = int(fx.size * 1.45)
    alt_cartao = (len(l_txt) * passo + 2 * pad - 8) if l_txt else 0
    base = H - margem_baixo
    y_cartao = base - alt_cartao
    if l_txt:
        caixa = [margem, y_cartao, W - margem, base]
        img = sombra(img, caixa, 34)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle(caixa, radius=34, fill=BRANCO + (248,))
        d.rounded_rectangle([margem, y_cartao, margem + 22, base], radius=11, fill=(38, 38, 44))
        for yy in range(int(y_cartao) + 16, base - 24, 40):
            d.rounded_rectangle([margem + 8, yy, margem + 14, yy + 22], radius=3, fill=tema["sol"])
        y = y_cartao + pad
        for l in l_txt:
            d.text((margem + pad + 6, y), l, font=fx, fill=tema["noite"])
            y += passo
    etq = etiquetas_titulo(l_tit, ft, tema["cor"], BRANCO, angulo=2.2 if capa else 1.6)
    y_tit = (y_cartao if l_txt else base) - etq.height + 34
    img.alpha_composite(etq, (margem - 26, y_tit))
    d = ImageDraw.Draw(img)
    if local:
        fl = fonte("forte", 30)
        pilula(d, (margem, y_tit - 64), local.upper(), fl, tema["sol"], tema["noite"], pad=(22, 10), icone_pin=True)
    if capa and total:
        fa = fonte("forte", 26)
        rot = "ARRASTA"
        lt = d.textlength(rot, font=fa) + 40
        x0 = W - margem - lt - 48
        x1, y1 = pilula(d, (x0, y_tit - 64), rot + "      ", fa, BRANCO, tema["noite"], pad=(24, 12))
        ym, xs = (y_tit - 64 + y1) / 2, x1 - 58
        d.line([(xs, ym), (xs + 30, ym)], fill=tema["cor"], width=6)
        d.polygon([(xs + 22, ym - 12), (xs + 38, ym), (xs + 22, ym + 12)], fill=tema["cor"])
    return img.convert("RGB")


def fundo_marca(tema):
    img = fundo_gradiente(*tema["fundo"]).convert("RGBA")
    deco = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dd = ImageDraw.Draw(deco)
    dd.ellipse([-260, -200, 420, 480], fill=BRANCO + (30,))
    dd.ellipse([700, H - 450, 1400, H + 250], fill=BRANCO + (40,))
    dd.ellipse([760, -120, 1180, 300], fill=BRANCO + (28,))
    return Image.alpha_composite(img, deco)


def slide_ficha(ficha, n, total, tema):
    """Ficha técnica salvável: o slide que faz o pessoal salvar o post."""
    img = fundo_marca(tema)
    img = cabecalho(img, n, total, tema)
    d = ImageDraw.Draw(img)
    margem = 52
    itens = ficha.get("itens", [])[:7]
    fr = fonte("forte", 25)
    fv = fonte("semi", 34)
    larg_txt = W - 2 * margem - 2 * 44
    blocos = []
    for rotulo, valor in itens:
        lv = quebrar(d, valor, fv, larg_txt)
        blocos.append((rotulo.upper(), lv, 34 + len(lv) * int(fv.size * 1.32) + 30))
    alt_cartao = sum(b[2] for b in blocos) + 50
    y_cartao = max(300, (H - alt_cartao) // 2 + 70)
    caixa = [margem, y_cartao, W - margem, y_cartao + alt_cartao]
    img = sombra(img, caixa, 36)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(caixa, radius=36, fill=BRANCO + (250,))
    y = y_cartao + 34
    for i, (rotulo, lv, alt) in enumerate(blocos):
        if i:
            d.line([(margem + 44, y - 16), (W - margem - 44, y - 16)], fill=(225, 225, 230), width=2)
        d.ellipse([margem + 44, y + 6, margem + 60, y + 22], fill=tema["cor"])
        d.text((margem + 72, y), rotulo, font=fr, fill=tema["cor"])
        yy = y + 36
        for l in lv:
            d.text((margem + 44, yy), l, font=fv, fill=tema["noite"])
            yy += int(fv.size * 1.32)
        y += alt
    ft = fonte("titulo", 70)
    etq = etiquetas_titulo(quebrar(d, ficha.get("titulo", "Ficha da estrada").upper(), ft, W - 200), ft, tema["noite"], tema["sol"], angulo=-1.6)
    img.alpha_composite(etq, (margem - 20, y_cartao - etq.height + 30))
    d = ImageDraw.Draw(img)
    # selo "salva"
    fs = fonte("forte", 28)
    rot = "SALVA PRA TER NA HORA DO ROLÊ"
    lt = d.textlength(rot, font=fs)
    yb = min(H - 110, y_cartao + alt_cartao + 34)
    pilula(d, ((W - lt - 56) / 2, yb), rot, fs, tema["sol"], tema["noite"], pad=(28, 14))
    return img.convert("RGB")


# ---------------------------------------------------------------- mapa
def geocodificar(ponto, contexto=""):
    if "lat" in ponto and "lon" in ponto:
        return float(ponto["lat"]), float(ponto["lon"])
    consulta = ponto.get("busca") or f"{ponto['nome']}, {contexto}".strip(", ")
    r = requests.get("https://nominatim.openstreetmap.org/search", headers=UA, timeout=30,
                     params={"q": consulta, "format": "json", "limit": 1})
    r.raise_for_status()
    time.sleep(1.1)  # política de uso do Nominatim: 1 requisição por segundo
    res = r.json()
    if not res:
        raise RuntimeError(f"Não achei no mapa: {consulta}")
    return float(res[0]["lat"]), float(res[0]["lon"])


def rota_osrm(coords):
    caminho = ";".join(f"{lon:.5f},{lat:.5f}" for lat, lon in coords)
    r = requests.get(f"https://router.project-osrm.org/route/v1/driving/{caminho}", headers=UA, timeout=60,
                     params={"overview": "full", "geometries": "geojson"})
    r.raise_for_status()
    rota = r.json()["routes"][0]
    return [(lat, lon) for lon, lat in rota["geometry"]["coordinates"]], rota["distance"] / 1000


def _merc(lat, lon, z, ts):
    n = ts * 2 ** z
    x = (lon + 180) / 360 * n
    s = math.sin(math.radians(max(-85, min(85, lat))))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return x, y


# Tiles do OpenStreetMap (256 px) ampliados 2x: rótulos maiores, legíveis no celular.
TILES = [
    ("https://tile.openstreetmap.org/{z}/{x}/{y}.png", 512, "© colaboradores do OpenStreetMap"),
]


def montar_base(caixa_geo, largura, altura):
    """Busca os tiles e devolve (imagem, função de projeção, atribuição)."""
    (la0, lo0, la1, lo1) = caixa_geo
    for url, ts, atrib in TILES:
        z = 16
        while z > 3:
            x0, y0 = _merc(la1, lo0, z, ts)
            x1, y1 = _merc(la0, lo1, z, ts)
            if (x1 - x0) <= largura and (y1 - y0) <= altura:
                break
            z -= 1
        x0, y0 = _merc(la1, lo0, z, ts)
        x1, y1 = _merc(la0, lo1, z, ts)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        ox, oy = cx - W / 2, cy - H / 2
        base = Image.new("RGB", (W, H), (235, 232, 225))
        try:
            for tx in range(int(ox // ts), int((ox + W) // ts) + 1):
                for ty in range(int(oy // ts), int((oy + H) // ts) + 1):
                    if ty < 0 or ty >= 2 ** z:
                        continue
                    r = requests.get(url.format(z=z, x=tx % (2 ** z), y=ty), headers=UA, timeout=30)
                    r.raise_for_status()
                    t = Image.open(BytesIO(r.content)).convert("RGB")
                    if t.width != ts:
                        t = t.resize((ts, ts), Image.LANCZOS)
                    base.paste(t, (int(tx * ts - ox), int(ty * ts - oy)))
        except Exception as e:
            print("Tiles falharam em", url.split("/")[2], e)
            continue

        def proj(lat, lon, z=z, ts=ts, ox=ox, oy=oy):
            x, y = _merc(lat, lon, z, ts)
            return x - ox, y - oy
        return base, proj, atrib
    return None, None, None


def slide_mapa(mapa, n, total, tema, contexto=""):
    pontos = mapa["pontos"]
    coords = [geocodificar(p, contexto) for p in pontos]
    linha, km = coords, None
    if mapa.get("rota", True) and len(coords) >= 2:
        try:
            linha, km = rota_osrm(coords)
        except Exception as e:
            print("OSRM falhou, uso linha reta:", e)
    lats = [c[0] for c in linha]
    lons = [c[1] for c in linha]
    dlat, dlon = max(lats) - min(lats), max(lons) - min(lons)
    caixa = (min(lats) - dlat * 0.12 - 0.01, min(lons) - dlon * 0.12 - 0.01,
             max(lats) + dlat * 0.12 + 0.01, max(lons) + dlon * 0.12 + 0.01)
    base, proj, atrib = montar_base(caixa, W - 260, H - 560)
    if base is None:
        raise RuntimeError("sem tiles de mapa")
    img = ImageEnhance.Color(base).enhance(1.1).convert("RGBA")
    img = Image.alpha_composite(img, degrade_vertical((0, 0, 0), (0, 170), (80, 0)))
    img = Image.alpha_composite(img, degrade_vertical(tema["noite"], (int(H * 0.70), H), (0, 200)))
    # rota
    camada = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(camada)
    pts = [proj(la, lo) for la, lo in linha]
    if len(pts) >= 2 and mapa.get("rota", True):
        d.line(pts, fill=(255, 255, 255, 255), width=22, joint="curve")
        d.line(pts, fill=tema["cor"] + (255,), width=12, joint="curve")
    img = Image.alpha_composite(img, camada.filter(ImageFilter.GaussianBlur(0.6)))
    d = ImageDraw.Draw(img)
    fn = fonte("titulo", 30)
    fl = fonte("forte", 27)
    for i, ((la, lo), p) in enumerate(zip(coords, pontos), 1):
        x, y = proj(la, lo)
        d.ellipse([x - 26, y - 26, x + 26, y + 26], fill=BRANCO)
        d.ellipse([x - 21, y - 21, x + 21, y + 21], fill=tema["noite"])
        d.text((x, y), str(i), font=fn, fill=tema["sol"], anchor="mm")
        nome = p.get("rotulo", p["nome"])
        lt = d.textlength(nome, font=fl)
        lado = p.get("lado") or ("e" if x > W * 0.62 else "d")
        lx = x - 36 - lt - 32 if lado == "e" else x + 36
        lx = max(16, min(W - lt - 48, lx))
        img = sombra(img, [lx, y - 24, lx + lt + 32, y + 24], 24, 3, 6, 70)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([lx, y - 24, lx + lt + 32, y + 24], radius=24, fill=BRANCO + (245,))
        d.text((lx + 16, y), nome, font=fl, fill=tema["noite"], anchor="lm")
    img = cabecalho(img, n, total, tema)
    d = ImageDraw.Draw(img)
    ft = fonte("titulo", 66)
    etq = etiquetas_titulo([mapa.get("titulo", "O caminho").upper()], ft, tema["cor"], BRANCO, angulo=1.6)
    resumo = mapa.get("resumo") or ""
    if km and not mapa.get("sem_km"):
        resumo = (f"≈ {round(km / 10) * 10:.0f} km pela estrada" + (f" · {resumo}" if resumo else ""))
    y_base = H - 52
    if resumo:
        fx = fonte("forte", 34)
        lt = d.textlength(resumo, font=fx)
        y_base -= 74
        pilula(d, (52, y_base), resumo, fx, tema["sol"], tema["noite"], pad=(26, 14))
    img.alpha_composite(etq, (26, y_base - etq.height + 10))
    d = ImageDraw.Draw(img)
    fa = fonte("texto", 18)
    d.text((W - 20, H - 14), atrib, font=fa, fill=(255, 255, 255), anchor="rb")
    return img.convert("RGB"), km


# ---------------------------------------------------------------- fechamento
def estrada(img, tema, topo=960):
    """Estrada sinuosa saindo do pé do slide rumo ao logo, com faixa amarela tracejada."""
    camada = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(camada)
    passos = 80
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


def slide_final(titulo, texto, n, total, tema, botoes=None):
    img = fundo_marca(tema)
    raios = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dr = ImageDraw.Draw(raios)
    cx, cy = W // 2, 400 + (H - 1350) // 2
    for i in range(24):
        a0 = math.radians(i * 15)
        a1 = math.radians(i * 15 + 6)
        dr.polygon([(cx, cy), (cx + 900 * math.cos(a0), cy + 900 * math.sin(a0)),
                    (cx + 900 * math.cos(a1), cy + 900 * math.sin(a1))], fill=BRANCO + (18,))
    img = Image.alpha_composite(img, raios)
    oy = (H - 1350) // 2
    img = estrada(img, tema, topo=H - 390 - oy)
    img = cabecalho(img, n, total, tema, y0=46 + (104 if oy else 0))
    d = ImageDraw.Draw(img)
    lg = logo_redondo(380, borda=14, cor_borda=BRANCO)
    if lg:
        img = sombra(img, [cx - 204, cy - 204, cx + 204, cy + 204], 204, 14, 24, 90)
        img.alpha_composite(lg, (cx - lg.width // 2, cy - lg.height // 2))
        d = ImageDraw.Draw(img)
    ft = fonte("titulo", 80)
    fx = fonte("texto", 35)
    y = 630 + oy
    for l in quebrar(d, titulo.upper(), ft, W - 140):
        d.text((W / 2 + 5, y + 6), l, font=ft, fill=(0, 0, 0), anchor="mt")
        d.text((W / 2, y), l, font=ft, fill=BRANCO, anchor="mt")
        y += int(ft.size * 1.12)
    y += 18
    for l in quebrar(d, texto, fx, W - 200):
        d.text((W / 2 + 2, y + 3), l, font=fx, fill=(0, 0, 0), anchor="mt")
        d.text((W / 2, y), l, font=fx, fill=BRANCO, anchor="mt")
        y += int(fx.size * 1.45)
    # chamadas: envio por DM é o sinal que mais pesa pra alcançar quem não segue
    fb = fonte("forte", 29)
    botoes = botoes or ["MANDA PRO PARCEIRO", "SALVA PRO ROLÊ"]
    larguras = [d.textlength(b, font=fb) + 56 for b in botoes]
    x = (W - sum(larguras) - 20) / 2
    yb = max(y + 36, H - 290 - oy)
    for b, lw in zip(botoes, larguras):
        pilula(d, (x, yb), b, fb, BRANCO, tema["noite"], pad=(28, 14))
        x += lw + 20
    fs = fonte("titulo", 40)
    rod = "SEGUE @ALFORJEABERTO"
    lt = d.textlength(rod, font=fs)
    pilula(d, ((W - lt - 64) / 2, yb + 94), rod, fs, tema["sol"], tema["noite"], pad=(32, 14))
    return img.convert("RGB")


def story_aviso(foto, post, tema):
    """Story 1080x1920 avisando do post novo."""
    usar_formato(1080, 1920)
    try:
        img = realcar(cobrir(foto)).convert("RGBA")
        img = Image.alpha_composite(img, degrade_vertical((0, 0, 0), (0, 400), (120, 0)))
        img = Image.alpha_composite(img, degrade_vertical(tema["noite"], (900, H), (0, 210)))
        img = cabecalho(img, 0, 0, tema, y0=130)
        d = ImageDraw.Draw(img)
        fx = fonte("titulo", 46)
        pilula(d, (60, 1040), "POST NOVO NO PERFIL", fx, tema["sol"], tema["noite"], pad=(30, 16))
        ft = fonte("titulo", 96)
        etq = etiquetas_titulo(quebrar(d, post["titulo"].upper(), ft, W - 200), ft, tema["cor"], BRANCO)
        img.alpha_composite(etq, (30, 1150))
        d = ImageDraw.Draw(img)
        y = 1150 + etq.height + 30
        if post.get("gancho"):
            fg = fonte("semi", 44)
            for l in quebrar(d, post["gancho"], fg, W - 140):
                d.text((64, y), l, font=fg, fill=BRANCO)
                y += 58
        fa = fonte("forte", 38)
        pilula(d, (60, y + 34), "VEM VER NO NOSSO PERFIL", fa, BRANCO, tema["noite"], pad=(28, 14))
        return img.convert("RGB")
    finally:
        usar_formato(1080, 1350)


# ---------------------------------------------------------------- reel
def quadros_reel(fotos_slides, post, tema, pasta):
    """Versões 9:16 dos slides de foto, com o card fora da área coberta pela interface do Reels."""
    usar_formato(1080, 1920)
    destino = pasta / "reel"
    destino.mkdir(exist_ok=True)
    for velho in destino.glob("*.jpg"):
        velho.unlink()
    try:
        for i, (foto, s) in enumerate(fotos_slides, 1):
            capa = i == 1
            titulo = s["titulo"]
            texto = s.get("texto_reel") or s.get("texto", "")
            if capa:
                texto = ""
            img = slide_foto(foto, titulo, texto, 0, 0, tema, capa=capa,
                             local=post.get("local") if capa else None,
                             gancho=(post.get("reel", {}).get("gancho") or post.get("gancho")) if capa else None,
                             margem_baixo=430, topo=150)
            img.save(destino / f"{i:02d}.jpg", "JPEG", quality=90)
        fim = post.get("reel", {}).get("fim") or "Roteiro completo, ficha e mapa no carrossel do perfil"
        img = slide_final(post["fechamento"]["titulo"], fim, 0, 0, tema)
        img.save(destino / f"{len(fotos_slides) + 1:02d}.jpg", "JPEG", quality=90)
    finally:
        usar_formato(1080, 1350)


def render_reel(pasta, post):
    """Monta o MP4 9:16 com zoom lento em cada quadro e transições."""
    quadros = sorted((pasta / "reel").glob("*.jpg"))
    if not quadros:
        raise RuntimeError("sem quadros do reel")
    saida = pasta / "reel.mp4"
    fps, dur, trans = 30, 2.6, 0.4
    entradas, filtros = [], []
    for i, q in enumerate(quadros):
        d = 3.4 if i == 0 else (3.2 if i == len(quadros) - 1 else dur)
        frames = int((d + trans) * fps)
        entradas += ["-i", str(q)]  # uma imagem só: o zoompan gera os quadros
        zoom = "1+0.0009*on" if i % 2 == 0 else "1.08-0.0009*on"
        filtros.append(f"[{i}:v]scale=2160:3840,zoompan=z='{zoom}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
                       f":d={frames}:s=1080x1920:fps={fps},setsar=1,format=yuv420p[v{i}]")
    atual, t = "v0", 3.4 if len(quadros) > 1 else 0
    for i in range(1, len(quadros)):
        filtros.append(f"[{atual}][v{i}]xfade=transition=slideleft:duration={trans}:offset={t:.2f}[x{i}]")
        atual = f"x{i}"
        t += dur if i < len(quadros) - 1 else 0
    total = 3.4 + dur * (len(quadros) - 2) + 3.2 + trans
    musicas = sorted(MUSICAS.glob("*.mp3")) + sorted(MUSICAS.glob("*.m4a")) if MUSICAS.exists() else []
    n_in = len(quadros)
    if musicas:
        musica = musicas[numero_post(post["id"]) % len(musicas)]
        entradas += ["-i", str(musica)]
        filtros.append(f"[{n_in}:a]atrim=0:{total:.2f},afade=t=in:d=0.4,afade=t=out:st={total - 1.5:.2f}:d=1.5,"
                       f"aresample=48000[a]")
    else:
        entradas += ["-f", "lavfi", "-t", f"{total:.2f}", "-i", "anullsrc=r=48000:cl=stereo"]
        filtros.append(f"[{n_in}:a]anull[a]")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", *entradas, "-filter_complex", ";".join(filtros),
           "-map", f"[{atual}]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-maxrate", "8M", "-bufsize", "16M",
           "-profile:v", "high", "-pix_fmt", "yuv420p", "-r", str(fps), "-g", str(fps * 2),
           "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-shortest", "-movflags", "+faststart", str(saida)]
    subprocess.run(cmd, check=True)
    return saida, ("musica" if musicas else "sem-musica")


# ---------------------------------------------------------------- git
def git(*args):
    subprocess.run(["git", *args], cwd=ROOT, check=True)


def commit_push(msg):
    git("add", "-A")
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT).returncode == 0:
        return
    git("commit", "-m", msg)
    for tentativa in range(3):
        if subprocess.run(["git", "push"], cwd=ROOT).returncode == 0:
            return
        git("pull", "--rebase")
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


def esperar(container, token, tentativas=40, pausa=5):
    for _ in range(tentativas):
        st = api("GET", container, fields="status_code,status", access_token=token)
        if st.get("status_code") == "FINISHED":
            return
        if st.get("status_code") == "ERROR":
            raise RuntimeError(f"Container {container} falhou: {st.get('status')}")
        time.sleep(pausa)
    raise RuntimeError("Tempo esgotado esperando o Instagram processar a mídia")


def criar_item(ig_id, token, url, alt):
    """Item de carrossel com texto alternativo; se a API recusar o alt_text, vai sem."""
    try:
        return api("POST", f"{ig_id}/media", image_url=url, is_carousel_item="true", alt_text=alt[:1000], access_token=token)["id"]
    except RuntimeError as e:
        print("alt_text recusado, sigo sem:", e)
        return api("POST", f"{ig_id}/media", image_url=url, is_carousel_item="true", access_token=token)["id"]


def publicar_carrossel(ig_id, token, urls, alts, legenda):
    filhos = []
    for u, a in zip(urls, alts):
        c = criar_item(ig_id, token, u, a)
        esperar(c, token)
        filhos.append(c)
    car = api("POST", f"{ig_id}/media", media_type="CAROUSEL", children=",".join(filhos), caption=legenda, access_token=token)["id"]
    esperar(car, token)
    pub = api("POST", f"{ig_id}/media_publish", creation_id=car, access_token=token)
    print("Publicado! ID:", pub["id"])
    return pub["id"]


def publicar_story(ig_id, token, url):
    c = api("POST", f"{ig_id}/media", media_type="STORIES", image_url=url, access_token=token)["id"]
    esperar(c, token)
    pub = api("POST", f"{ig_id}/media_publish", creation_id=c, access_token=token)
    print("Story publicado:", pub["id"])
    return pub["id"]


def publicar_reel(ig_id, token, video, legenda, capa_url=None, teste=True):
    """Envia o vídeo direto (upload resumível) e publica. Tenta primeiro como Reel de teste
    (mostrado antes pra quem não segue); se a conta não puder, publica normal."""
    tentativas = []
    if teste:
        tentativas.append({"trial_params": json.dumps({"graduation_strategy": "SS_PERFORMANCE"})})
    tentativas.append({"share_to_feed": "true"})
    ultimo = None
    for extra in tentativas:
        try:
            params = dict(media_type="REELS", upload_type="resumable", caption=legenda, access_token=token, **extra)
            if capa_url:
                params["cover_url"] = capa_url
            c = api("POST", f"{ig_id}/media", **params)["id"]
            tamanho = video.stat().st_size
            r = requests.post(f"{RUPLOAD}/{c}", data=video.read_bytes(), timeout=600, headers={
                "Authorization": f"OAuth {token}", "offset": "0", "file_size": str(tamanho)})
            if r.status_code >= 300:
                raise RuntimeError(f"upload do vídeo falhou: {r.status_code} {r.text[:300]}")
            esperar(c, token, tentativas=60, pausa=10)
            pub = api("POST", f"{ig_id}/media_publish", creation_id=c, access_token=token)
            print("Reel publicado:", pub["id"], "(teste)" if "trial_params" in extra else "")
            return pub["id"], ("teste" if "trial_params" in extra else "normal")
        except RuntimeError as e:
            print("Tentativa de Reel falhou:", e)
            ultimo = e
    raise ultimo


# ---------------------------------------------------------------- métricas
METRICAS_INSIGHTS = [
    ["reach", "saved", "shares", "views", "total_interactions", "likes", "comments"],
    ["reach", "saved", "shares", "views"],
    ["reach", "saved"],
]


def atualizar_metricas(token_usuario):
    """Guarda o desempenho de cada post pra gente aprender o que funciona."""
    ig_id, token = conta_instagram(token_usuario)
    perfil = api("GET", ig_id, fields="followers_count,media_count,username", access_token=token)
    midias = api("GET", f"{ig_id}/media", fields="id,caption,media_type,media_product_type,timestamp,like_count,comments_count,permalink",
                 limit=50, access_token=token).get("data", [])
    por_id = {}
    for f in PUBLICADOS.glob("*.json"):
        p = json.loads(f.read_text(encoding="utf-8"))
        for chave in ("media_id", "reel_id"):
            if p.get(chave):
                por_id[p[chave]] = (p["id"], "carrossel" if chave == "media_id" else "reel", p.get("tipo", ""))
    linhas = []
    sem_insights = None
    for m in midias:
        ins = {}
        for lista in METRICAS_INSIGHTS:
            try:
                dados = api("GET", f"{m['id']}/insights", metric=",".join(lista), access_token=token)
                ins = {d["name"]: (d.get("values") or [{}])[0].get("value", d.get("total_value", {}).get("value")) for d in dados.get("data", [])}
                break
            except RuntimeError as e:
                sem_insights = str(e)[:200]
        post_id, formato, tipo = por_id.get(m["id"], ("", m.get("media_product_type", ""), ""))
        linhas.append({
            "media_id": m["id"], "post": post_id, "formato": formato or m.get("media_type"), "tipo": tipo,
            "data": m.get("timestamp", "")[:16], "curtidas": m.get("like_count"), "comentarios": m.get("comments_count"),
            "alcance": ins.get("reach"), "salvamentos": ins.get("saved"), "envios": ins.get("shares"),
            "views": ins.get("views"), "interacoes": ins.get("total_interactions"), "link": m.get("permalink"),
            "inicio_legenda": (m.get("caption") or "").split("\n")[0][:80],
        })
    DADOS.mkdir(exist_ok=True)
    hist_arq = DADOS / "seguidores.json"
    hist = json.loads(hist_arq.read_text()) if hist_arq.exists() else []
    hoje = time.strftime("%Y-%m-%d", hora_brasilia())
    hist = [h for h in hist if h["data"] != hoje] + [{"data": hoje, "seguidores": perfil.get("followers_count")}]
    hist_arq.write_text(json.dumps(hist, ensure_ascii=False, indent=1))
    (DADOS / "metricas.json").write_text(json.dumps({"atualizado": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
                                                      "perfil": perfil, "midias": linhas}, ensure_ascii=False, indent=1))

    def pontos(l):
        return (l["envios"] or 0) * 4 + (l["salvamentos"] or 0) * 3 + (l["comentarios"] or 0) * 2 + (l["curtidas"] or 0)
    md = [f"# Métricas @{perfil.get('username')}", "",
          f"Atualizado: {time.strftime('%d/%m/%Y %H:%M', hora_brasilia())} (Brasília) · Seguidores: **{perfil.get('followers_count')}** · Posts: {perfil.get('media_count')}", ""]
    if sem_insights and all(l["alcance"] is None for l in linhas):
        md += ["> Alcance/salvamentos/envios indisponíveis: o token precisa da permissão `instagram_manage_insights`.", ""]
    md += ["Pontuação = envios×4 + salvamentos×3 + comentários×2 + curtidas (os sinais que mais pesam no algoritmo).", "",
           "| # | Data | Post | Formato | Alcance | Curt. | Coment. | Salv. | Envios | Pontos |", "|---|---|---|---|---|---|---|---|---|---|"]
    for i, l in enumerate(sorted(linhas, key=pontos, reverse=True), 1):
        nome = l["post"] or l["inicio_legenda"][:30]
        md.append(f"| {i} | {l['data'][:10]} | [{nome}]({l['link']}) | {l['formato']} | {l['alcance'] or '-'} | {l['curtidas'] or 0} | "
                  f"{l['comentarios'] or 0} | {l['salvamentos'] if l['salvamentos'] is not None else '-'} | "
                  f"{l['envios'] if l['envios'] is not None else '-'} | {pontos(l)} |")
    (DADOS / "METRICAS.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"Métricas: {len(linhas)} mídias, {perfil.get('followers_count')} seguidores")


# ---------------------------------------------------------------- legenda
def limitar_hashtags(tags):
    lista = re.findall(r"#\w+", tags or "", flags=re.UNICODE)
    vistos, saida = set(), []
    for t in lista:
        if t.lower() not in vistos:
            vistos.add(t.lower())
            saida.append(t)
    if "#alforjeaberto" not in vistos:
        saida = saida[:MAX_HASHTAGS - 1] + ["#alforjeaberto"]
    return " ".join(saida[:MAX_HASHTAGS])


def texto_alt(post, s=None, tipo="foto"):
    if tipo == "foto":
        return f"Foto de {s['titulo']} — {post['titulo']}, {post.get('local', '')}. {s.get('texto', '')}"
    if tipo == "ficha":
        itens = "; ".join(f"{a}: {b}" for a, b in post["ficha"].get("itens", []))
        return f"Ficha técnica de {post['titulo']}. {itens}"
    if tipo == "mapa":
        return f"Mapa da rota de {post['titulo']} passando por " + ", ".join(p.get("rotulo", p["nome"]) for p in post["mapa"]["pontos"])
    return f"Arte de encerramento do perfil Alforje Aberto: {post['fechamento']['titulo']}. {post['fechamento']['texto']}"


# ---------------------------------------------------------------- principal
def dentro_da_janela(modo):
    if os.environ.get("FORCAR") == "1":
        return True
    h = hora_brasilia().tm_hour
    ini, fim = JANELA[modo]
    if ini <= h < fim:
        return True
    print(f"Fora da janela de {modo} ({ini}h-{fim}h Brasília, agora {h}h). Nada a fazer.")
    return False


def ja_saiu_hoje(campo="publicado_em"):
    hoje = time.strftime("%Y-%m-%d", hora_brasilia())
    for f in PUBLICADOS.glob("*.json"):
        pub = json.loads(f.read_text(encoding="utf-8")).get(campo, "")
        if pub:
            t = time.mktime(time.strptime(pub, "%Y-%m-%d %H:%M UTC")) - time.timezone - 3 * 3600
            if time.strftime("%Y-%m-%d", time.gmtime(t)) == hoje:
                return True
    return False


def montar_carrossel(post, pasta, tema):
    usadas, creditos, foto_capa = set(), [], None
    slides = post["slides"][:7]
    generico = post.get("tipo") == "dica"
    alts, fotos_slides = [], []
    for velho in pasta.glob("[0-9][0-9].jpg"):
        velho.unlink()
    # o mapa depende de rede (geocodificação, rota, tiles): resolve antes pra numerar certo
    n_ficha = 1 if post.get("ficha") else 0
    total = min(10, len(slides) + n_ficha + (1 if post.get("mapa") else 0) + 1)
    img_mapa = None
    if post.get("mapa"):
        try:
            img_mapa, km = slide_mapa(post["mapa"], len(slides) + n_ficha + 1, total, tema, contexto=post.get("local", ""))
            if km:
                post["km_rota"] = round(km)
        except Exception as e:
            print("Mapa não saiu, sigo sem ele:", e)
            total -= 1
    n = 0
    for s in slides:
        foto, cred = None, None
        if n == 0 or s.get("moto"):
            for termo in (f"{s['foto']} motorcycle", f"{post['titulo']} motorcycle", f"{post['titulo']} motorcyclist"):
                foto, cred = buscar_foto(termo, usadas, generico)
                if foto is not None:
                    break
        if foto is None:
            foto, cred = buscar_foto(s["foto"], usadas, generico)
        if foto is None and not generico:
            foto, cred = buscar_foto(post["titulo"], usadas)
        if foto is None and post.get("local") and not generico:
            foto, cred = buscar_foto(post["titulo"] + " " + post["local"].split(",")[0], usadas)
        if foto is None and foto_capa:
            foto, cred = foto_capa, None
        if foto is None:
            sys.exit(f"Nenhuma foto encontrada para: {s['foto']}")
        foto_capa = foto_capa or foto
        if cred and cred not in creditos:
            creditos.append(cred)
        n += 1
        img = slide_foto(foto, s["titulo"], s.get("texto", ""), n, total, tema, capa=(n == 1),
                         local=post.get("local") if n == 1 else None, gancho=post.get("gancho") if n == 1 else None)
        img.save(pasta / f"{n:02d}.jpg", "JPEG", quality=92)
        alts.append(texto_alt(post, s))
        fotos_slides.append((foto, s))
    if post.get("ficha"):
        n += 1
        slide_ficha(post["ficha"], n, total, tema).save(pasta / f"{n:02d}.jpg", "JPEG", quality=92)
        alts.append(texto_alt(post, tipo="ficha"))
    if img_mapa is not None:
        n += 1
        img_mapa.save(pasta / f"{n:02d}.jpg", "JPEG", quality=92)
        alts.append(texto_alt(post, tipo="mapa"))
    n += 1
    fim = post["fechamento"]
    slide_final(fim["titulo"], fim["texto"], n, total, tema, botoes=fim.get("botoes")).save(pasta / f"{n:02d}.jpg", "JPEG", quality=92)
    alts.append(texto_alt(post, tipo="final"))
    return n, alts, creditos, foto_capa, fotos_slides, img_mapa is not None


def modo_carrossel(dry):
    if not dry and os.environ.get("FORCAR") != "1":
        if ja_saiu_hoje():
            print("Já saiu post hoje. Nada a fazer.")
            return
        if not dentro_da_janela("carrossel"):
            return
    arquivos = sorted(FILA.glob("*.json"))
    if not arquivos:
        sys.exit("Fila vazia: nenhum post para publicar.")
    if len(arquivos) <= 3:
        print(f"AVISO: só {len(arquivos)} posts na fila.")
    arq = arquivos[0]
    post = json.loads(arq.read_text(encoding="utf-8"))
    print("Post:", post["titulo"])

    garantir_fontes()
    pasta = MEDIA / post["id"]
    pasta.mkdir(parents=True, exist_ok=True)
    tema = tema_do_post(post["id"])
    total, alts, creditos, foto_capa, fotos_slides, mapa_ok = montar_carrossel(post, pasta, tema)

    legenda = post["legenda"].strip()
    if creditos:
        legenda += "\n\n📸 Fotos: " + "; ".join(creditos)
    if mapa_ok:
        legenda += "\n🗺️ Mapa: © colaboradores do OpenStreetMap"
    legenda += "\n\n🤖 Post criado por IA\n\n" + limitar_hashtags(post["hashtags"])
    (pasta / "legenda.txt").write_text(legenda, encoding="utf-8")
    (pasta / "alt.json").write_text(json.dumps(alts, ensure_ascii=False, indent=1), encoding="utf-8")

    # extras: story e quadros do reel
    story_aviso(foto_capa, post, tema).save(pasta / "story.jpg", "JPEG", quality=90)
    try:
        quadros_reel(fotos_slides, post, tema, pasta)
        if dry:
            render_reel(pasta, post)
    except Exception as e:
        print("Quadros do reel falharam:", e)

    if dry:
        print("DRY_RUN: imagens geradas em", pasta)
        commit_push(f"Prévia: {post['titulo']}")
        return

    commit_push(f"Mídia: {post['titulo']}")
    time.sleep(20)
    ig_id, token = conta_instagram(os.environ["IG_USER_TOKEN"])
    urls = [f"{REPO_RAW}/media/{post['id']}/{i:02d}.jpg" for i in range(1, total + 1)]
    media_id = publicar_carrossel(ig_id, token, urls, alts, legenda)

    PUBLICADOS.mkdir(parents=True, exist_ok=True)
    post["publicado_em"] = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    post["media_id"] = media_id
    try:
        post["story_id"] = publicar_story(ig_id, token, f"{REPO_RAW}/media/{post['id']}/story.jpg")
    except Exception as e:
        print("Story não saiu:", e)
    (PUBLICADOS / arq.name).write_text(json.dumps(post, ensure_ascii=False, indent=2), encoding="utf-8")
    arq.unlink()
    commit_push(f"Publicado: {post['titulo']}")
    saida = os.environ.get("GITHUB_OUTPUT")
    if saida:
        with open(saida, "a") as f:
            f.write("publicou=true\n")


def legenda_reel(post):
    r = post.get("reel", {})
    gancho = r.get("legenda") or post.get("gancho") or post["titulo"]
    linhas = [gancho, "", f"📍 {post['titulo']} — {post.get('local', '')}",
              "🗺️ Ficha, mapa e dicas no carrossel do perfil.", "",
              r.get("pergunta") or "Manda pra quem iria contigo 🏍️", "", "🤖 Criado por IA", "",
              limitar_hashtags(post["hashtags"])]
    return "\n".join(linhas)


def modo_reel(dry):
    candidatos = []
    for f in sorted(PUBLICADOS.glob("*.json")):
        p = json.loads(f.read_text(encoding="utf-8"))
        if p.get("media_id") and not p.get("reel_id") and (MEDIA / p["id"] / "reel").exists():
            candidatos.append((f, p))
    if not candidatos:
        print("Nenhum post esperando Reel.")
        return
    arq, post = candidatos[-1]
    if not dry and os.environ.get("FORCAR") != "1":
        if ja_saiu_hoje("reel_em"):
            print("Já saiu Reel hoje. Nada a fazer.")
            return
        if not dentro_da_janela("reel"):
            return
    print("Reel:", post["titulo"])
    pasta = MEDIA / post["id"]
    video, audio = render_reel(pasta, post)
    print("Vídeo:", video, f"{video.stat().st_size / 1e6:.1f} MB", audio)
    if dry:
        return
    ig_id, token = conta_instagram(os.environ["IG_USER_TOKEN"])
    capa = f"{REPO_RAW}/media/{post['id']}/reel/01.jpg"
    reel_id, como = publicar_reel(ig_id, token, video, legenda_reel(post), capa_url=capa)
    post["reel_id"] = reel_id
    post["reel_modo"] = como
    post["reel_em"] = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    arq.write_text(json.dumps(post, ensure_ascii=False, indent=2), encoding="utf-8")
    video.unlink(missing_ok=True)  # não guarda o mp4 no git: os quadros bastam pra refazer
    commit_push(f"Reel: {post['titulo']}")


def metricas_velhas(horas=6):
    arq = DADOS / "metricas.json"
    if not arq.exists():
        return True
    try:
        t = time.mktime(time.strptime(json.loads(arq.read_text())["atualizado"], "%Y-%m-%d %H:%M UTC")) - time.timezone
        return time.time() - t > horas * 3600
    except Exception:
        return True


def main():
    dry = os.environ.get("DRY_RUN") == "1"
    modo = (os.environ.get("MODO") or "carrossel").strip()
    if modo == "metricas":
        atualizar_metricas(os.environ["IG_USER_TOKEN"])
        commit_push("Métricas")
        return
    if modo == "reel":
        modo_reel(dry)
    else:
        modo_carrossel(dry)
    if not dry and os.environ.get("IG_USER_TOKEN") and metricas_velhas():
        try:
            atualizar_metricas(os.environ["IG_USER_TOKEN"])
            commit_push("Métricas")
        except SystemExit:
            raise
        except Exception as e:
            print("Métricas falharam (não afeta a publicação):", e)


if __name__ == "__main__":
    main()
