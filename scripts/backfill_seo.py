#!/usr/bin/env python3
"""
Backfill SEO untuk artikel LensaTerkini yang sudah terbit sebelum template
baru: suntikkan meta description + canonical (+ og:description/og:url)
ke file HTML artikel di root repo yang belum memilikinya.

Idempotent: file yang sudah punya description & canonical tidak diubah.
Jalankan dari root repo:  python3 scripts/backfill_seo.py [--dry-run]
Setelah jalan, commit file yang berubah. Artikel baru tidak perlu script
ini — template main_scraper.py sudah menghasilkan description + canonical.
"""
import html as html_lib
import os
import re
import sys

SITE_URL = "https://lensaterkini.my.id"
LEWATI = {"index.html", "search.html", "kontak.html", "tentang.html", "privasi.html"}


def deskripsi_dari_html(konten_html, maks=155):
    teks = re.sub(r"<script.*?</script>|<style.*?</style>", " ", konten_html, flags=re.I | re.S)
    # Ambil paragraf pertama yang cukup panjang, bukan judul/nav.
    for p in re.findall(r"<p[^>]*>(.*?)</p>", teks, flags=re.I | re.S):
        bersih = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", p)).strip()
        if len(bersih) >= 60:
            if len(bersih) <= maks:
                return bersih
            potong = bersih[:maks].rsplit(" ", 1)[0]
            return potong + "…"
    bersih = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", teks)).strip()
    return bersih[:maks].rsplit(" ", 1)[0] + "…" if len(bersih) > maks else bersih


def backfill_file(path, dry_run=False):
    nama = os.path.basename(path)
    konten = open(path, encoding="utf-8").read()
    punya_desc = 'name="description"' in konten
    punya_canonical = 'rel="canonical"' in konten
    if punya_desc and punya_canonical:
        return False
    url = f"{SITE_URL}/{nama}"
    sisipan = []
    if not punya_desc:
        desc = html_lib.escape(deskripsi_dari_html(konten), quote=True)
        sisipan.append(f'<meta name="description" content="{desc}">')
        if 'property="og:description"' not in konten:
            sisipan.append(f'<meta property="og:description" content="{desc}">')
    if not punya_canonical:
        sisipan.append(f'<link rel="canonical" href="{url}">')
        if 'property="og:url"' not in konten:
            sisipan.append(f'<meta property="og:url" content="{url}">')
    if not sisipan:
        return False
    blok = "\n    ".join(sisipan)
    if "</title>" in konten:
        baru = konten.replace("</title>", f"</title>\n    {blok}", 1)
    elif "</head>" in konten:
        baru = konten.replace("</head>", f"    {blok}\n</head>", 1)
    else:
        print(f"  [LEWAT] {nama}: tidak ada </title>/</head>")
        return False
    if not dry_run:
        open(path, "w", encoding="utf-8").write(baru)
    print(f"  [{'DRY' if dry_run else 'OK'}] {nama}")
    return True


def main():
    dry_run = "--dry-run" in sys.argv
    root = os.getcwd()
    diubah = 0
    for nama in sorted(os.listdir(root)):
        if nama.endswith(".html") and nama not in LEWATI and not nama.startswith("page-"):
            if backfill_file(os.path.join(root, nama), dry_run):
                diubah += 1
    print(f"Selesai: {diubah} file {'akan' if dry_run else 'sudah'} di-backfill.")


if __name__ == "__main__":
    main()
