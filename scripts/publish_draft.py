"""Terbitkan satu draf LensaTerkini setelah review manusia.

Dipakai HANYA setelah PR draf di-merge ke main dan draf sudah dicek:
    python scripts/publish_draft.py <slug>

Yang dilakukan script ini (dan HANYA script ini):
1. Pindahkan drafts/<slug>.html ke root repo (<slug>.html).
2. Tambahkan artikel ke search.json (terbaru dulu).
3. Regenerasi index.html / sitemap.xml / search.html.
4. Ping Google Indexing API untuk URL yang baru terbit.
5. Hapus drafts/REVIEW-<slug>.md.

Jangan pindahkan draf ke root secara manual — sitemap dan pencarian
akan rusak kalau search.json tidak diperbarui.
"""
import json
import os
import re
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main_scraper as ms


def main():
    if len(sys.argv) != 2:
        print("Penggunaan: python scripts/publish_draft.py <slug>")
        return 1
    slug = sys.argv[1].strip()
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    os.chdir(root)

    path_draf = os.path.join("drafts", f"{slug}.html")
    path_terbit = os.path.join(f"{slug}.html")
    if not os.path.exists(path_draf):
        print(f"[GAGAL] Draf tidak ditemukan: {path_draf}")
        return 1
    if os.path.exists(path_terbit):
        print(f"[GAGAL] Artikel sudah terbit: {path_terbit}")
        return 1

    with open(path_draf, encoding="utf-8") as f:
        isi = f.read()
    judul_m = re.search(r"<title>(.*?)</title>", isi, re.DOTALL)
    judul = judul_m.group(1).replace(" | LensaTerkini", "").strip() if judul_m else slug
    gambar_m = re.search(r'<img[^>]+src="([^"]+)"', isi)
    gambar = gambar_m.group(1) if gambar_m else ms.GAMBAR_CADANGAN

    shutil.move(path_draf, path_terbit)
    print(f"[OK] Draf dipindahkan ke {path_terbit}")

    artikel_lama = []
    if os.path.exists("search.json"):
        try:
            with open("search.json", encoding="utf-8") as f:
                artikel_lama = json.load(f)
        except Exception:
            artikel_lama = []
    if any(i.get("slug") == slug for i in artikel_lama):
        print("[GAGAL] Slug sudah ada di search.json — batalkan, cek manual.")
        return 1
    semua = [{"judul": judul, "slug": slug, "gambar": gambar, "timestamp": int(time.time())}] + artikel_lama
    semua = sorted(semua, key=lambda x: x.get("timestamp", 0) or 0, reverse=True)

    ms.buat_index_html(semua)
    ms.buat_sitemap_xml(semua)
    ms.buat_sistem_pencarian(semua)
    print("[OK] index.html / sitemap.xml / search.json diperbarui.")

    path_review = os.path.join("drafts", f"REVIEW-{slug}.md")
    if os.path.exists(path_review):
        os.remove(path_review)

    ms.ping_google_indexing(f"{ms.SITE_URL}/{slug}.html")
    print(f"[SELESAI] Artikel terbit: {ms.SITE_URL}/{slug}.html")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
