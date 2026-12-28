# web-gosip-otomatis — LensaTerkini (lensaterkini.my.id)

Portal gosip & berita viral hari ini. Hosting: Cloudflare Pages.
Otomasi: GitHub Actions + Gemini, ala Writerify, dengan review gate.

## Cara kerja (baru, sejak PR fix/writerify-seo)

1. **Setiap hari 07:00 WIB** (00:00 UTC), workflow `.github/workflows/agc-bot.yml`
   jalan: baca RSS KapanLagi / Antara / SindoNews, tulis ulang dengan
   Gemini (gemini-2.5-flash, fallback gemini-2.0-flash), maks **2 draf**.
2. **Duplicate guard** sebelum menulis: slug sudah ada, kemiripan judul
   >70%, atau topik inti sama dalam 30 hari terakhir → dilewati.
3. **Draf HANYA ke `drafts/`** (HTML + `REVIEW-<slug>.md`). Workflow
   membuka **draft Pull Request** — tidak auto-merge, tidak mengubah
   index/sitemap/search.json, tidak ping Google Indexing API.
4. **Manusia me-review** drafnya, cek fakta ke sumber yang tercantum.
5. Setelah PR di-merge, terbitkan dengan:
   `python scripts/publish_draft.py <slug>`
   atau jalankan workflow manual "Publish Draft (Manual)". Script inilah
   yang memindahkan draf ke root, regenerasi index/sitemap/search.json,
   dan ping Google Indexing API.

## Halaman statis

- `tentang.html`, `kontak.html`, `privasi.html` — tertaut di footer
  semua halaman. **TODO pengguna: isi email redaksi sebenarnya di
  kontak.html** (saat ini masih placeholder `[ISI EMAIL REDAKSI]`).

## Yang masih butuh pengguna

- Verifikasi domain di Google Search Console dan Bing Webmaster Tools,
  submit sitemap.xml yang valid, minta indexing untuk 10 artikel pertama
  yang sudah diperbaiki.
- Review draf pertama yang dibuat workflow baru, lalu terbitkan 1-2
  artikel sebagai uji coba sebelum membiarkan jadwal harian berjalan.

## Rahasia

`GEMINI_API_KEY` dan `GCP_JSON_KEY` disimpan sebagai GitHub Secrets —
jangan pernah menuliskannya di file atau commit.
