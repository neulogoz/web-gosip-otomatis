"""LensaTerkini — Writerify-style automation (review gate).

Perubahan utama vs versi AGC lama:
1. SEO: sitemap.xml valid (ElementTree) dengan <lastmod> per artikel,
   diurutkan terbaru dulu; template artikel + homepage punya meta
   description, canonical, Open Graph, Twitter Card, JSON-LD NewsArticle
   + BreadcrumbList, alt gambar deskriptif, lazy loading.
2. Duplicate guard: slug, kemiripan judul >70%, dan topik inti yang
   sama dalam 30 hari terakhir akan dilewati (tidak dipublikasikan).
3. Prompt Gemini diganti total: faktual, berbasis sumber, judul maks
   65 karakter, tanpa clickbait ("Fakta Mengejutkan", "Alasan
   Sebenarnya", "Bikin Heboh", dll), tanpa spekulasi, tanpa fakta
   karangan. Model: gemini-2.5-flash (fallback gemini-2.0-flash).
   Tanpa safetySettings sama sekali — pakai default keamanan Gemini.
4. REVIEW GATE: artikel baru HANYA ditulis ke drafts/ sebagai HTML +
   file REVIEW-*.md. Bot TIDAK mengubah index.html / sitemap.xml /
   search.json dan TIDAK ping Google Indexing API. Workflow membuat
   Pull Request berisi draf tersebut; manusia me-review, lalu
   menerbitkan dengan scripts/publish_draft.py (baru setelah itu
   index/sitemap/search diperbarui dan Google di-ping).
5. Gambar: gambar sumber hanya dipakai dengan kredit sumber yang
   terlihat; kalau tidak ada gambar, pakai gambar cadangan Unsplash.
   Gambar berhak cipta TIDAK diunduh ke repo.

Rahasia (GEMINI_API_KEY, GCP_JSON_KEY) tetap dibaca dari environment
GitHub Actions — tidak pernah ditulis, dicetak, atau disimpan di file.
"""
import os
import random
import re
import glob
import time
import json
import math
import html as html_lib
import feedparser
import httpx
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from curl_cffi import requests as cffi_requests
import google.auth.transport.requests
from google.oauth2 import service_account
import requests

SITE_URL = "https://lensaterkini.my.id"

# === SUMBER RSS GOSIP/HIBURAN (nama, url) ===
RSS_SOURCES = [
    ("KapanLagi", "https://www.kapanlagi.com/feed/"),
    ("Antara", "https://www.antaranews.com/rss/hiburan"),
    ("SindoNews", "https://daerah.sindonews.com/rss"),
]
# Kompatibilitas: nama lama yang dipakai di tempat lain.
RSS_URLS = [url for _nama, url in RSS_SOURCES]

GAMBAR_CADANGAN = "https://images.unsplash.com/photo-1495020689067-958852a7765e?auto=format&fit=crop&w=800&q=80"
GAMBAR_CADANGAN_KREDIT = "Unsplash"
ARTIKEL_PER_HALAMAN = 12
MAKS_ARTIKEL_PER_JALAN = 2  # Writerify-style: drip, bukan banjir artikel.

GEMINI_MODELS = ["gemini-2.5-flash", "gemini-2.0-flash"]

# Frasa clickbait yang dilarang di judul maupun isi.
FRASA_CLICKBAIT = [
    "fakta mengejutkan", "alasan sebenarnya", "bikin heboh",
    "terbongkar", "terkuak", "mengguncang", "menggemparkan",
    "jangan kaget", "bikin melongo", "bikin geleng kepala",
]

STOPWORDS = {
    "yang", "dan", "di", "ke", "dari", "untuk", "dengan", "ini", "itu",
    "adalah", "akan", "telah", "sudah", "saat", "usai", "dalam", "pada",
    "atau", "juga", "tidak", "bukan", "oleh", "sebagai", "para", "sang",
    "the", "and", "for", "with", "from", "yang", "terbaru",
}


def ping_google_indexing(url_artikel):
    """Ping Google Indexing API — HANYA untuk artikel yang sudah terbit.

    Jangan dipanggil untuk draf. Dipanggil oleh scripts/publish_draft.py.
    """
    json_key_str = os.getenv("GCP_JSON_KEY")
    if not json_key_str:
        print("    -> [SKIPPED] GCP_JSON_KEY tidak ditemukan. Lewati Indexing API.")
        return

    try:
        credentials = service_account.Credentials.from_service_account_info(
            json.loads(json_key_str),
            scopes=['https://www.googleapis.com/auth/indexing']
        )

        auth_req = google.auth.transport.requests.Request()
        credentials.refresh(auth_req)

        endpoint = "https://indexing.googleapis.com/v3/urlNotifications:publish"
        headers = {
            "Authorization": f"Bearer {credentials.token}",
            "Content-Type": "application/json"
        }
        payload = {
            "url": url_artikel,
            "type": "URL_UPDATED"
        }

        response = requests.post(endpoint, json=payload, headers=headers)
        if response.status_code == 200:
            print("    -> [INDEXING SUKSES] Google telah di-ping untuk URL ini!")
        else:
            print(f"    -> [INDEXING GAGAL] Status {response.status_code}: {response.text}")
    except Exception as e:
        print(f"    -> [ERROR INDEXING]: {e}")


def ekstrak_gambar(entry):
    if 'media_content' in entry and len(entry.media_content) > 0:
        return entry.media_content[0]['url']
    if 'media_thumbnail' in entry and len(entry.media_thumbnail) > 0:
        return entry.media_thumbnail[0]['url']
    if 'links' in entry:
        for link in entry.links:
            if link.get('type', '').startswith('image/') or link.get('rel') == 'enclosure':
                return link.href
    konten_mentah = str(entry.get('content', [{}])[0].get('value', '')) + " " + str(entry.get('description', ''))
    img_match = re.search(r'(?:src|data-src|data-original|data-lazy-src)=["\'](https?://[^"\']+\.(?:jpg|jpeg|png|webp|gif)[^"\']*)["\']', konten_mentah, re.IGNORECASE)
    if img_match:
        return img_match.group(1)
    return GAMBAR_CADANGAN


def dapatkan_google_trends():
    try:
        url = "https://trends.google.com/trends/trendingsearches/daily/rss?geo=ID"
        response = cffi_requests.get(url, impersonate="chrome110", timeout=10.0)
        root = ET.fromstring(response.content)
        trends = [item.find('title').text for item in root.findall('.//item')[:5]]
        return ", ".join(trends)
    except Exception:
        return "gosip selebriti, artis viral, berita hiburan"


# ---------------------------------------------------------------------------
# Duplicate guard (Writerify: sitemap duplicate guard)
# ---------------------------------------------------------------------------
def normalisasi_teks(teks):
    teks = teks.lower()
    for frasa in FRASA_CLICKBAIT:
        teks = teks.replace(frasa, " ")
    teks = re.sub(r'[^a-z0-9\s]', ' ', teks)
    return re.sub(r'\s+', ' ', teks).strip()


def token_kunci(teks):
    return {
        kata for kata in normalisasi_teks(teks).split()
        if kata not in STOPWORDS and len(kata) >= 4
    }


def kemiripan_judul(judul_a, judul_b):
    """Jaccard similarity 0..1 atas token kunci dua judul."""
    a, b = token_kunci(judul_a), token_kunci(judul_b)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def cek_duplikat(artikel_lama, judul, slug, sekarang=None):
    """Kembalikan (is_duplikat, alasan).

    Duplikat jika salah satu benar:
    - slug sudah ada,
    - kemiripan judul > 70% dengan artikel mana pun,
    - topik inti yang sama sudah terbit dalam 30 hari terakhir
      (token kunci tumpang tindih >= 60%).
    """
    sekarang = sekarang or int(time.time())
    batas_30_hari = sekarang - 30 * 24 * 3600
    token_baru = token_kunci(judul)
    for item in artikel_lama or []:
        if item.get("slug") == slug:
            return True, f"slug sudah ada: {slug}"
        judul_lama = item.get("judul", "")
        if judul_lama and kemiripan_judul(judul, judul_lama) > 0.70:
            return True, f"judul mirip {kemiripan_judul(judul, judul_lama):.0%} dengan: {judul_lama}"
        ts = item.get("timestamp", 0) or 0
        if ts >= batas_30_hari and token_baru:
            token_lama = token_kunci(judul_lama)
            if token_lama and len(token_baru & token_lama) / len(token_baru) >= 0.60:
                return True, f"topik inti sama dengan artikel 30 hari terakhir: {judul_lama}"
    return False, ""


def meta_description_dari_html(konten_html, maks=155):
    teks = re.sub(r'<[^>]+>', ' ', konten_html or '')
    teks = html_lib.unescape(re.sub(r'\s+', ' ', teks)).strip()
    if len(teks) <= maks:
        return teks
    potong = teks[:maks].rsplit(' ', 1)[0]
    return potong + "…"


def bersihkan_judul_gemini(judul):
    """Judul dari Gemini: buang label, frasa clickbait, dan batasi 65 karakter."""
    judul = judul.replace('"', '').replace('*', '').replace('Judul:', '').strip()
    for frasa in FRASA_CLICKBAIT:
        judul = re.sub(re.escape(frasa), '', judul, flags=re.IGNORECASE)
    judul = re.sub(r'\s+', ' ', judul).strip(' -:–—')
    if len(judul) > 65:
        judul = judul[:65].rsplit(' ', 1)[0].strip()
    return judul


def parse_hasil_gemini(teks_hasil):
    """Pecah output Gemini -> (judul, konten_html, faq_html).

    Format yang diminta di prompt: baris pertama judul, lalu paragraf,
    lalu baris 'FAQ:' diikuti pasangan 'Q: ...' / 'A: ...'.
    """
    baris = [b.strip() for b in (teks_hasil or '').split('\n') if b.strip()]
    if len(baris) < 2:
        return None, None, None
    judul = bersihkan_judul_gemini(baris[0])
    isi, faq = [], []
    mode_faq = False
    pertanyaan = None
    for baris_teks in baris[1:]:
        if baris_teks.strip().lower().startswith('faq'):
            mode_faq = True
            continue
        if mode_faq:
            if baris_teks.startswith(('Q:', 'Q.', 'Tanya:')):
                pertanyaan = re.sub(r'^(Q:|Q\.|Tanya:)\s*', '', baris_teks).strip()
            elif baris_teks.startswith(('A:', 'A.', 'Jawab:')) and pertanyaan:
                jawaban = re.sub(r'^(A:|A\.|Jawab:)\s*', '', baris_teks).strip()
                faq.append((pertanyaan, jawaban))
                pertanyaan = None
            elif pertanyaan:
                faq.append((pertanyaan, baris_teks))
                pertanyaan = None
        else:
            isi.append(baris_teks)
    if len(isi) < 3:
        return None, None, None
    konten_html = "".join(f"<p>{html_lib.escape(p)}</p>\n" for p in isi)
    faq_html = ""
    if faq:
        bagian = "".join(
            f"<h3>{html_lib.escape(q)}</h3>\n<p>{html_lib.escape(a)}</p>\n"
            for q, a in faq[:3]
        )
        faq_html = "<h2>Pertanyaan yang Sering Diajukan</h2>\n" + bagian
    return judul, konten_html, faq_html


def rewrite_dengan_gemini(teks_asli, sumber_nama="", sumber_url=""):
    """Writerify-style: faktual, berbasis sumber, tanpa clickbait/spekulasi.

    Model: gemini-2.5-flash, fallback gemini-2.0-flash. Tanpa
    safetySettings sama sekali — pakai default keamanan Gemini.
    Mengembalikan (judul, konten_html, faq_html) atau (None, None, None).
    """
    kata_kunci_trending = dapatkan_google_trends()
    raw_keys = os.getenv("GEMINI_API_KEY", "")
    kumpulan_key = [k.strip() for k in raw_keys.split(",") if k.strip()]

    if not kumpulan_key:
        print("    -> [ERROR] GEMINI_API_KEY tidak ditemukan di sistem!")
        return None, None, None

    prompt = f"""Tulis artikel berita hiburan berdasarkan FAKTA di bawah ini saja.

SUMBER: {sumber_nama} ({sumber_url})
FAKTA ASLI: {teks_asli}
KATA KUNCI TRENDING (pakai hanya kalau relevan, jangan dipaksakan): {kata_kunci_trending}

ATURAN WAJIB:
1. Hanya tulis fakta yang ada di FAKTA ASLI. Jangan menambah, menebak, atau
   mengarang nama, tanggal, angka, kutipan, atau peristiwa. Kalau sesuatu
   belum dikonfirmasi, tulis "belum dikonfirmasi".
2. DILARANG memakai frasa clickbait seperti "Fakta Mengejutkan",
   "Alasan Sebenarnya", "Bikin Heboh", "Terbongkar", "Terkuak",
   "Mengguncang", atau "Menggemparkan". DILARANG memakai emoji.
3. Baris PERTAMA adalah judul: spesifik, faktual, maks 65 karakter,
   sebutkan subjek dan peristiwa utamanya. Contoh yang baik:
   "Poster Resmi Berbagi Suami 2.0 Dirilis, Ini Jadwal Tayangnya".
4. Paragraf pertama langsung menjawab: apa, siapa, kapan, di mana.
   Lalu 5-7 paragraf yang menjelaskan latar, konteks, dan apa yang
   sudah dikonfirmasi. Sebutkan nama sumber ({sumber_nama}) di dalam
   teks saat merujuk fakta.
5. Akhiri dengan baris "FAQ:" lalu 3 pasangan tanya-jawab singkat
   (format "Q: ..." dan "A: ...") yang jawabannya ada di artikel.
6. Bahasa Indonesia yang jelas dan netral, gaya jurnalisme, bukan gosip
   yang didramatisasi.
"""

    payload = {"contents": [{"parts": [{"text": prompt}]}]}

    for model in GEMINI_MODELS:
        for index_key, api_key in enumerate(kumpulan_key):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
            for percobaan in range(2):
                try:
                    print(f"    -> Gemini {model}, key ke-{index_key + 1}, percobaan {percobaan + 1}/2")
                    response = httpx.post(url, json=payload, headers={'Content-Type': 'application/json'}, timeout=60.0)
                    data = response.json()

                    if "candidates" in data:
                        teks_hasil = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                        judul, konten_html, faq_html = parse_hasil_gemini(teks_hasil)
                        if judul and konten_html:
                            return judul, konten_html, faq_html
                        print("    -> [SISTEM] Output Gemini tidak sesuai format, coba lagi.")
                        continue

                    error_msg = data.get('error', {}).get('message', '')
                    if "quota" in error_msg.lower() or "exceeded" in error_msg.lower() or "high demand" in error_msg.lower() or "429" in str(data):
                        print("    -> [SISTEM] Terkena limit! Melompat ke API Key / model berikutnya...")
                        break
                    time.sleep(10)
                except Exception as e:
                    print(f"    -> [ERROR] {e}")
                    time.sleep(10)
    return None, None, None


def bersihkan_judul(judul):
    judul_bersih = re.sub(r'[^a-zA-Z0-9\s-]', '', judul)
    return re.sub(r'\s+', '-', judul_bersih.strip()).lower()


def get_histats_code():
    return """
        <div style="display:none;">
            <script type="text/javascript">var _Hasync= _Hasync|| [];
            _Hasync.push(['Histats.start', '1,5055003,4,0,0,0,00010000']);
            _Hasync.push(['Histats.fasi', '1']);
            _Hasync.push(['Histats.track_hits', '']);
            (function() {
            var hs = document.createElement('script'); hs.type = 'text/javascript'; hs.async = true;
            hs.src = ('//s10.histats.com/js15_as.js');
            (document.getElementsByTagName('head')[0] || document.getElementsByTagName('body')[0]).appendChild(hs);
            })();</script>
            <noscript><a href="/" target="_blank"><img  src="//sstatic1.histats.com/0.gif?5055003&101" alt="hit tracker" border="0"></a></noscript>
        </div>
    """


def footer_links_html():
    return (
        '<nav class="mt-4 text-sm text-gray-400">'
        '<a href="/tentang.html" class="hover:text-white mx-2">Tentang</a> | '
        '<a href="/kontak.html" class="hover:text-white mx-2">Kontak</a> | '
        '<a href="/privasi.html" class="hover:text-white mx-2">Privasi</a>'
        '</nav>'
    )


def buat_halaman_html(judul, konten, image_url, slug, artikel_lama,
                      sumber_nama="", sumber_url="", tanggal=None,
                      faq_html="", output_dir="."):
    """Bangun satu halaman artikel lengkap SEO.

    tanggal: datetime (UTC). Kalau kosong, dipakai waktu sekarang.
    output_dir: "." untuk artikel terbit, "drafts" untuk draf review.
    Mengembalikan path file yang ditulis.
    """
    sekarang = tanggal or datetime.now(timezone.utc)
    tanggal_iso = sekarang.strftime("%Y-%m-%dT%H:%M:%SZ")
    tanggal_tampil = sekarang.strftime("%d %B %Y")
    url_artikel = f"{SITE_URL}/{slug}.html"
    deskripsi = meta_description_dari_html(konten)
    judul_esc = html_lib.escape(judul)

    # Kredit gambar: gambar sumber dipakai dengan kredit yang terlihat;
    # gambar cadangan Unsplash juga diberi kredit. Gambar berhak cipta
    # TIDAK diunduh ke repo.
    if image_url == GAMBAR_CADANGAN:
        kredit_nama, kredit_url = GAMBAR_CADANGAN_KREDIT, "https://unsplash.com"
        kredit_html = (
            '<p class="text-xs text-gray-500 mt-2">Gambar: '
            f'<a href="{kredit_url}" target="_blank" rel="noopener">{kredit_nama}</a>'
            ' (gambar ilustrasi bebas lisensi).</p>'
        )
    elif sumber_url:
        kredit_nama = sumber_nama or "Sumber"
        kredit_html = (
            '<p class="text-xs text-gray-500 mt-2">Gambar: '
            f'<a href="{html_lib.escape(sumber_url)}" target="_blank" rel="noopener">{html_lib.escape(kredit_nama)}</a>'
            ' (gambar milik sumber, dipakai dengan kredit).</p>'
        )
    else:
        kredit_html = ""

    schema_dict = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "NewsArticle",
                "headline": judul,
                "description": deskripsi,
                "image": [image_url],
                "datePublished": tanggal_iso,
                "dateModified": tanggal_iso,
                "author": {"@type": "Organization", "name": "Redaksi LensaTerkini", "url": SITE_URL + "/"},
                "publisher": {
                    "@type": "Organization",
                    "name": "LensaTerkini",
                    "url": SITE_URL + "/",
                },
                "mainEntityOfPage": {"@type": "WebPage", "@id": url_artikel},
            },
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "Beranda", "item": SITE_URL + "/"},
                    {"@type": "ListItem", "position": 2, "name": judul, "item": url_artikel},
                ],
            },
        ],
    }
    baca_juga_html = ""
    if artikel_lama and len(artikel_lama) >= 3:
        pilihan = random.sample(artikel_lama, min(4, len(artikel_lama)))
        baca_juga_html = "<div class='mt-10 bg-gray-50 p-6 rounded-xl border border-gray-200'><h3 class='text-xl font-bold text-red-600 mb-4 border-b border-gray-200 pb-2'>Berita Terkait Lainnya</h3><ul class='space-y-3'>"
        for item in pilihan:
            baca_juga_html += f"<li><a href='/{item['slug']}.html' class='text-gray-800 font-semibold hover:text-red-600 transition-colors flex items-start gap-2'><span class='text-red-500 mt-1'>&rarr;</span> <span>{html_lib.escape(item['judul'])}</span></a></li>"
        baca_juga_html += "</ul></div>"

    sumber_html = ""
    if sumber_nama and sumber_url:
        sumber_html = (
            '<p class="text-sm text-gray-500 mt-6 border-t pt-4">Sumber: '
            f'<a href="{html_lib.escape(sumber_url)}" target="_blank" rel="noopener">{html_lib.escape(sumber_nama)}</a>. '
            'Artikel ini ditulis berdasarkan fakta dari sumber tersebut.</p>'
        )

    histats_html = get_histats_code()
    footer_links = footer_links_html()

    html_template = f"""<!DOCTYPE html>
<html lang="id">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{judul_esc} | LensaTerkini</title>
    <meta name="description" content="{html_lib.escape(deskripsi, quote=True)}">
    <link rel="canonical" href="{url_artikel}">
    <meta property="og:type" content="article">
    <meta property="og:title" content="{judul_esc}">
    <meta property="og:description" content="{html_lib.escape(deskripsi, quote=True)}">
    <meta property="og:url" content="{url_artikel}">
    <meta property="og:image" content="{html_lib.escape(image_url, quote=True)}">
    <meta property="og:site_name" content="LensaTerkini">
    <meta name="twitter:card" content="summary_large_image">
    <meta name="twitter:title" content="{judul_esc}">
    <meta name="twitter:description" content="{html_lib.escape(deskripsi, quote=True)}">
    <meta name="twitter:image" content="{html_lib.escape(image_url, quote=True)}">
    <script type="application/ld+json">{json.dumps(schema_dict, ensure_ascii=False)}</script>
    <script src="https://cdn.tailwindcss.com"></script>
    <style>.content p {{ margin-bottom: 1.25rem; font-size: 1.125rem; line-height: 1.75; color: #374151; }}</style>
</head>
<body class="bg-gray-50 font-sans antialiased">
    <nav class="bg-white shadow-md border-b-4 border-red-600 sticky top-0 z-50">
        <div class="max-w-5xl mx-auto px-4 py-4 flex flex-col sm:flex-row justify-between items-center gap-4">
            <a href="/" class="text-2xl font-extrabold text-red-600 tracking-tighter">LENSA<span class="text-gray-800">TERKINI</span></a>
            <form action="/search.html" method="GET" class="flex w-full sm:w-auto">
                <input type="text" name="q" placeholder="Cari gosip..." class="w-full sm:w-64 px-4 py-2 border border-gray-300 rounded-l-md focus:outline-none focus:border-red-500" required>
                <button type="submit" class="bg-red-600 text-white px-4 py-2 rounded-r-md hover:bg-red-700">Cari</button>
            </form>
        </div>
    </nav>
    <main class="max-w-3xl mx-auto px-4 py-8">
        <h1 class="text-3xl md:text-4xl font-bold text-gray-900 mb-2 leading-tight">{judul_esc}</h1>
        <p class="text-sm text-gray-500 mb-4">Redaksi LensaTerkini &middot; {tanggal_tampil}</p>
        <div class="flex justify-center mb-6 bg-gray-100 p-2 rounded">
            <script>atOptions = {{ 'key' : '34e8a8453e65d906ec3b64040798743a', 'format' : 'iframe', 'height' : 50, 'width' : 320, 'params' : {{}} }};</script>
            <script src="https://www.highrevenueformat.com/34e8a8453e65d906ec3b64040798743a/invoke.js"></script>
        </div>
        <img src="{html_lib.escape(image_url, quote=True)}" onerror="this.onerror=null;this.src='{GAMBAR_CADANGAN}';" alt="{judul_esc}" loading="lazy" width="1200" height="630" class="w-full h-auto object-cover rounded-xl shadow-lg mb-2 aspect-video">
        {kredit_html}
        <div class="content bg-white p-6 md:p-8 rounded-xl shadow-sm border border-gray-100 mt-6">
            {konten}
            {faq_html}
            {sumber_html}
            {baca_juga_html}
        </div>
    </main>
    <footer class="bg-gray-800 text-white text-center py-6 mt-12">
        <p class="text-sm text-gray-400">&copy; 2026 LensaTerkini Network.</p>
        {footer_links}
        {histats_html}
    </footer>
    <script src="https://pl31470708.profitableratecpmnetwork.com/6f/e7/76/6fe776724aa6c362b50373f1a2c3d422.js"></script>
</body>
</html>"""
    os.makedirs(output_dir, exist_ok=True)
    path_file = os.path.join(output_dir, f"{slug}.html")
    with open(path_file, "w", encoding="utf-8") as f:
        f.write(html_template)
    print(f"    -> [SUKSES] {path_file} disimpan!")
    return path_file


def buat_index_html(semua_artikel):
    histats_html = get_histats_code()
    footer_links = footer_links_html()
    total_halaman = math.ceil(len(semua_artikel) / ARTIKEL_PER_HALAMAN) if len(semua_artikel) > 0 else 1
    deskripsi_home = "LensaTerkini — portal gosip dan berita viral hari ini dari dunia hiburan tanah air, ditulis berdasarkan fakta dari sumber resmi."

    for page in range(1, total_halaman + 1):
        start_idx = (page - 1) * ARTIKEL_PER_HALAMAN
        artikel_page = semua_artikel[start_idx:start_idx + ARTIKEL_PER_HALAMAN]
        grid_html = "".join([f'<div class="bg-white rounded-xl overflow-hidden shadow-md hover:shadow-xl transition-shadow duration-300 flex flex-col"><a href="/{i["slug"]}.html"><img src="{html_lib.escape(i["gambar"], quote=True)}" onerror="this.onerror=null;this.src=\'{GAMBAR_CADANGAN}\';" alt="{html_lib.escape(i["judul"], quote=True)}" loading="lazy" width="800" height="450" class="w-full h-48 object-cover"></a><div class="p-5 flex flex-col flex-grow"><a href="/{i["slug"]}.html" class="text-lg font-bold text-gray-800 hover:text-red-600 line-clamp-3 leading-snug mb-4">{html_lib.escape(i["judul"])}</a><div class="mt-auto"><a href="/{i["slug"]}.html" class="inline-block bg-red-50 text-red-600 text-sm font-semibold px-4 py-2 rounded-full hover:bg-red-600 hover:text-white transition-colors">Baca &rarr;</a></div></div></div>' for i in artikel_page])

        paginasi_html = '<div class="flex justify-center mt-12 space-x-2">'
        if page > 1:
            paginasi_html += f'<a href="/{"index.html" if page==2 else f"page-{page-1}.html"}" class="px-4 py-2 bg-white text-red-600 border border-red-600 rounded font-bold">&laquo; Sebelumnya</a>'
        paginasi_html += f'<span class="px-4 py-2 bg-gray-100 text-gray-700 rounded font-semibold">Halaman {page} dari {total_halaman}</span>'
        if page < total_halaman:
            paginasi_html += f'<a href="/page-{page+1}.html" class="px-4 py-2 bg-red-600 text-white rounded font-bold">Selanjutnya &raquo;</a>'
        paginasi_html += '</div>'

        url_halaman = SITE_URL + ("/" if page == 1 else f"/page-{page}.html")
        html_template = f'<!DOCTYPE html><html lang="id"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"><title>LensaTerkini - Portal Gosip &amp; Berita Viral Hari Ini</title><meta name="description" content="{deskripsi_home}"><link rel="canonical" href="{url_halaman}"><meta property="og:type" content="website"><meta property="og:title" content="LensaTerkini - Portal Gosip &amp; Berita Viral Hari Ini"><meta property="og:description" content="{deskripsi_home}"><meta property="og:url" content="{url_halaman}"><meta property="og:site_name" content="LensaTerkini"><meta name="twitter:card" content="summary_large_image"><script src="https://cdn.tailwindcss.com"></script></head><body class="bg-gray-100 font-sans antialiased"><nav class="bg-white shadow-md border-b-4 border-red-600 sticky top-0 z-50"><div class="max-w-5xl mx-auto px-4 py-4 flex flex-col sm:flex-row justify-between items-center gap-4"><a href="/" class="text-2xl font-extrabold text-red-600 tracking-tighter">LENSA<span class="text-gray-800">TERKINI</span></a><form action="/search.html" method="GET" class="flex w-full sm:w-auto"><input type="text" name="q" placeholder="Cari gosip..." class="w-full sm:w-64 px-4 py-2 border border-gray-300 rounded-l-md focus:outline-none focus:border-red-500" required><button type="submit" class="bg-red-600 text-white px-4 py-2 rounded-r-md hover:bg-red-700">Cari</button></form></div></nav><div class="bg-gray-800 text-white text-center py-10 px-4 mb-8"><h1 class="text-3xl md:text-5xl font-bold mb-3">Kabar Sensasional Hari Ini</h1><p class="text-gray-300 md:text-lg">Berita paling viral dan terpanas dari dunia hiburan tanah air.</p></div><div class="max-w-5xl mx-auto px-4 pb-12"><div class="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-6">{grid_html}</div>{paginasi_html}</div><footer class="bg-gray-800 text-white text-center py-6"><p class="text-sm text-gray-400">&copy; 2026 LensaTerkini Network.</p>{footer_links}{histats_html}</footer><script src="https://pl31470708.profitableratecpmnetwork.com/6f/e7/76/6fe776724aa6c362b50373f1a2c3d422.js"></script></body></html>'
        with open("index.html" if page == 1 else f"page-{page}.html", "w", encoding="utf-8") as f:
            f.write(html_template)


def buat_sitemap_xml(semua_artikel):
    """Sitemap XML yang valid, terbaru dulu, <lastmod> di setiap URL."""
    urlset = ET.Element("urlset", {"xmlns": "http://www.sitemaps.org/schemas/sitemap/0.9"})
    hari_ini = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def tambah_url(loc, lastmod):
        url_el = ET.SubElement(urlset, "url")
        loc_el = ET.SubElement(url_el, "loc")
        loc_el.text = loc
        lastmod_el = ET.SubElement(url_el, "lastmod")
        lastmod_el.text = lastmod

    tambah_url(SITE_URL + "/", hari_ini)
    terurut = sorted(semua_artikel, key=lambda x: x.get("timestamp", 0) or 0, reverse=True)
    for item in terurut:
        ts = item.get("timestamp", 0) or 0
        try:
            lastmod = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        except Exception:
            lastmod = hari_ini
        tambah_url(f"{SITE_URL}/{item['slug']}.html", lastmod)

    tree = ET.ElementTree(urlset)
    ET.indent(tree, space="  ")
    tree.write("sitemap.xml", encoding="utf-8", xml_declaration=True)
    print(f"    -> [SUKSES] sitemap.xml ditulis ({len(terurut)} artikel, terbaru dulu).")


def buat_sistem_pencarian(semua_artikel):
    with open("search.json", "w", encoding="utf-8") as f:
        json.dump(semua_artikel, f)
    histats_html = get_histats_code()
    footer_links = footer_links_html()
    html_search = f'<!DOCTYPE html><html lang="id"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"><title>Pencarian - LensaTerkini</title><meta name="description" content="Cari berita gosip dan hiburan di LensaTerkini."><link rel="canonical" href="{SITE_URL}/search.html"><script src="https://cdn.tailwindcss.com"></script></head><body class="bg-gray-100 font-sans antialiased"><nav class="bg-white shadow-md border-b-4 border-red-600 sticky top-0 z-50"><div class="max-w-5xl mx-auto px-4 py-4 flex flex-col sm:flex-row justify-between items-center gap-4"><a href="/" class="text-2xl font-extrabold text-red-600 tracking-tighter">LENSA<span class="text-gray-800">TERKINI</span></a><form action="/search.html" method="GET" class="flex w-full sm:w-auto"><input type="text" name="q" id="searchInputTop" placeholder="Cari gosip..." class="w-full sm:w-64 px-4 py-2 border border-gray-300 rounded-l-md focus:outline-none focus:border-red-500"><button type="submit" class="bg-red-600 text-white px-4 py-2 rounded-r-md hover:bg-red-700">Cari</button></form></div></nav><div class="max-w-5xl mx-auto px-4 py-8 min-h-screen"><h1 class="text-2xl font-bold mb-6">Hasil Pencarian: <span id="keywordDisplay" class="text-red-600">...</span></h1><div id="searchResults" class="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-6"><p class="text-gray-500 col-span-full">Memuat hasil pencarian...</p></div></div><footer class="bg-gray-800 text-white text-center py-6"><p class="text-sm text-gray-400">&copy; 2026 LensaTerkini Network.</p>{footer_links}{histats_html}</footer><script>const urlParams = new URLSearchParams(window.location.search); const query = urlParams.get("q"); const gambarCadangan = "{GAMBAR_CADANGAN}"; if(query) {{ document.getElementById("keywordDisplay").innerText = \'"\' + query + \'"\'; document.getElementById("searchInputTop").value = query; fetch("/search.json").then(response => response.json()).then(data => {{ const results = data.filter(item => item.judul.toLowerCase().includes(query.toLowerCase())); const resultsContainer = document.getElementById("searchResults"); resultsContainer.innerHTML = ""; if(results.length > 0) {{ results.forEach(item => {{ resultsContainer.innerHTML += `<div class="bg-white rounded-xl overflow-hidden shadow-md hover:shadow-xl flex flex-col"><a href="/${{item.slug}}.html"><img src="${{item.gambar}}" onerror="this.onerror=null;this.src=\'${{gambarCadangan}}\';" alt="${{item.judul}}" loading="lazy" class="w-full h-48 object-cover"></a><div class="p-5 flex flex-col flex-grow"><a href="/${{item.slug}}.html" class="text-lg font-bold text-gray-800 hover:text-red-600 mb-4">${{item.judul}}</a><div class="mt-auto"><a href="/${{item.slug}}.html" class="inline-block bg-red-50 text-red-600 text-sm font-semibold px-4 py-2 rounded-full">Baca &rarr;</a></div></div></div>`; }}); }} else {{ resultsContainer.innerHTML = \'<p class="text-gray-500 col-span-full font-semibold">Maaf, berita tidak ditemukan.</p>\'; }} }}); }}</script></body></html>'
    with open("search.html", "w", encoding="utf-8") as f:
        f.write(html_search)


# ---------------------------------------------------------------------------
# Review gate: draf TIDAK diterbitkan langsung
# ---------------------------------------------------------------------------
def tulis_draft(judul, konten_html, faq_html, gambar, slug, sumber_nama, sumber_url, judul_rss):
    """Tulis draf artikel + file review. Kembalikan path draf."""
    sekarang = datetime.now(timezone.utc)
    path_draf = buat_halaman_html(
        judul, konten_html, gambar, slug, [],
        sumber_nama=sumber_nama, sumber_url=sumber_url,
        tanggal=sekarang, faq_html=faq_html, output_dir="drafts",
    )
    ringkasan = f"""# Review draf: {judul}

- Slug: `{slug}`
- Sumber: {sumber_nama} — {sumber_url}
- Judul RSS asli: {judul_rss}
- Gambar: {gambar}
- Dibuat (UTC): {sekarang.strftime("%Y-%m-%dT%H:%M:%SZ")}
- File draf: `drafts/{slug}.html` (belum terbit — tidak ada di index/sitemap)

## Checklist review (centang sebelum terbit)
- [ ] Judul <= 65 karakter, spesifik, tanpa clickbait
- [ ] Fakta sudah dicek ke sumber di atas, tidak ada karangan
- [ ] Tidak ada spekulasi / rumor tanpa label "belum dikonfirmasi"
- [ ] Kredit gambar dan sumber terlihat di halaman
- [ ] Tidak ada duplikat judul/topik di search.json

## Cara menerbitkan setelah review
Jalankan (setelah PR ini di-merge): `python scripts/publish_draft.py {slug}`
Script itu yang memindahkan draf ke root, memperbarui index/sitemap/
search.json, dan ping Google Indexing API.
"""
    path_review = os.path.join("drafts", f"REVIEW-{slug}.md")
    with open(path_review, "w", encoding="utf-8") as f:
        f.write(ringkasan)
    return path_draf


def jalankan_bot():
    """Jalankan bot: maks 2 draf baru per hari, ke drafts/ saja.

    TIDAK mengubah index.html / sitemap.xml / search.json dan TIDAK
    ping Google Indexing API. Itu baru terjadi saat publish_draft.py
    dijalankan manusia setelah review.
    """
    print(f"=== MEMULAI BOT PADA {datetime.now()} ===")
    artikel_lama = []
    if os.path.exists("search.json"):
        try:
            with open("search.json", "r", encoding="utf-8") as f:
                data_lama = json.load(f)
                artikel_lama = [i for i in data_lama if not i["slug"].startswith("google")]
        except Exception:
            pass

    draf_baru = []
    total_draf = 0
    batas_artikel = MAKS_ARTIKEL_PER_JALAN
    sumber_acak = list(RSS_SOURCES)
    random.shuffle(sumber_acak)

    for sumber_nama, rss in sumber_acak:
        if total_draf >= batas_artikel:
            break
        try:
            print(f"\n[+] Membaca RSS {sumber_nama}: {rss}")
            response = cffi_requests.get(rss, impersonate="chrome110", timeout=30.0)
            feed = feedparser.parse(response.content)
            for entry in feed.entries[:3]:
                if total_draf >= batas_artikel:
                    break
                # Duplicate guard (pra-Gemini): judul RSS sudah pernah terbit?
                slug_rss = bersihkan_judul(entry.title)
                duplikat, alasan = cek_duplikat(artikel_lama, entry.title, slug_rss)
                if duplikat:
                    print(f"    -> [DUPLIKAT, lewati] {alasan}")
                    continue
                teks_asli = re.sub(r'<[^>]+>', '', entry.get('description', '') or entry.title)
                if len(teks_asli) > 10:
                    sumber_url = entry.get('link', rss)
                    judul_baru, konten_baru, faq_baru = rewrite_dengan_gemini(
                        f"Judul: {entry.title}. Fakta: {teks_asli}",
                        sumber_nama=sumber_nama, sumber_url=sumber_url,
                    )
                    if judul_baru and konten_baru:
                        slug = bersihkan_judul(judul_baru)
                        duplikat, alasan = cek_duplikat(artikel_lama, judul_baru, slug)
                        if duplikat:
                            print(f"    -> [DUPLIKAT, lewati] {alasan}")
                            continue
                        gambar = ekstrak_gambar(entry)
                        tulis_draft(judul_baru, konten_baru, faq_baru, gambar, slug,
                                    sumber_nama, sumber_url, entry.title)
                        draf_baru.append({"judul": judul_baru, "slug": slug, "gambar": gambar, "timestamp": int(time.time())})
                        total_draf += 1
                        time.sleep(15)
        except Exception as e:
            print(f"[-] Gagal RSS {rss}: {e}")

    os.makedirs("drafts", exist_ok=True)
    with open(os.path.join("drafts", "README.md"), "w", encoding="utf-8") as f:
        f.write("""# Draf artikel — REVIEW GATE

Folder ini berisi draf artikel yang dibuat otomatis oleh GitHub Actions
(main_scraper.py). Draf di sini BELUM terbit: tidak ada di index.html,
sitemap.xml, atau search.json, dan Google Indexing API tidak di-ping.

Cara review:
1. Buka file `drafts/<slug>.html` dan `drafts/REVIEW-<slug>.md`.
2. Cek fakta ke sumber yang tercantum, perbaiki judul/isi bila perlu.
3. Kalau sudah layak, terbitkan dengan: `python scripts/publish_draft.py <slug>`
   (jalankan dari root repo, setelah PR draf ini di-merge ke main).
   Script itu yang memindahkan draf ke root, memperbarui index/sitemap/
   search.json, dan ping Google Indexing API.

Jangan pernah memindahkan file draf ke root secara manual tanpa
memperbarui search.json — sitemap dan pencarian akan rusak.
""")

    if draf_baru:
        tanggal = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with open(os.path.join("drafts", f"review-summary-{tanggal}.md"), "w", encoding="utf-8") as f:
            f.write(f"# Ringkasan draf {tanggal}\n\n")
            for d in draf_baru:
                f.write(f"- {d['judul']} — `drafts/{d['slug']}.html` (review: `drafts/REVIEW-{d['slug']}.md`)\n")
        print(f"\n=== SELESAI: {len(draf_baru)} draf baru di drafts/ (BELUM terbit) ===")
    else:
        print("\n=== SELESAI: tidak ada draf baru (semua dilewati duplicate guard / gagal) ===")


if __name__ == "__main__":
    jalankan_bot()
    print("=== SELESAI ===")
