# Draf artikel — REVIEW GATE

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
