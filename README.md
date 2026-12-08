# SLR Citation Graph & Analisis Ko-Sitasi

Aplikasi web interaktif (terinspirasi dari [citationgraph.org](https://citationgraph.org/)) untuk mengekstrak daftar referensi jurnal, membangun graf hubungan paper–paper dan jurnal–jurnal, serta menganalisis **ko-sitasi tertinggi** pada studi *Systematic Literature Review* (SLR).

## Fitur Utama

1. **Ekstraksi Referensi Multi-Sumber (Tahap 6)**
   - Mengambil daftar pustaka tiap studi berdasarkan prioritas: **OpenAlex API** → **Crossref API** → **Semantic Scholar API** → **Ekstraksi PDF lokal (PyMuPDF)**.
   - Normalisasi identitas unik referensi (`DOI`, `OpenAlex ID`, atau judul+tahun ternormalisasi) agar referensi yang sama dihitung sebagai satu node.
   - Menghasilkan tabel panjang `data/studi_referensi.csv` (satu baris per pasangan studi–referensi).
2. **4 Mode Graf Interaktif**
   - **Ko-Sitasi Jurnal (Venue)**: Mengidentifikasi jurnal mana yang paling sering dikutip bersama dan memiliki nilai *Weighted Degree* ko-sitasi tertinggi.
   - **Ko-Sitasi Referensi (Paper)**: Menghubungkan dua referensi yang dikutip bersama oleh paper korpus yang sama (*fondasi intelektual*).
   - **Kopling Paper–Paper**: Menghubungkan paper-paper dalam korpus yang berbagi referensi yang sama (*tema riset terkini*).
   - **Sitasi Langsung**: Graf berarah (`Paper Seed → Referensi` dan `Paper → Paper` intra-korpus).
3. **Metrik Jaringan & Deteksi Klaster Louvain**
   - Menghitung `Degree`, `Weighted Degree`, `Betweenness Centrality` (jembatan antar-klaster), `Density`, dan `Modularity`.
   - Filter interaktif untuk ambang batas `k` (min. kutipan), `w` (min. ko-sitasi), `s` (min. kopling), serta pencarian kata kunci boolean (`kata1 && kata2, kata3`).
4. **Input & Ekspor Fleksibel**
   - Mendukung upload `.csv`, `.ris`, `.bib` (BibTeX), atau daftar DOI.
   - Ekspor hasil ke CSV (`ranking_jurnal_kositasi.csv`, `ranking_referensi_kositasi.csv`, `studi_referensi.csv`) dan `.graphml` (untuk Gephi/VOSviewer).

---

## Menjalankan dengan Docker (Port Unik per Mahasiswa)

Agar tidak terjadi bentrok port saat dideploy di server bersama, setiap mahasiswa menggunakan `HOST_PORT` yang berbeda (pada proyek ini default-nya `9034`).

### Opsi 1: Menggunakan `docker compose` (Direkomendasikan)

1. Salin `.env.example` menjadi `.env`:
   ```bash
   cp .env.example .env
   ```
2. Edit `.env` dan pastikan `HOST_PORT` dan `STUDENT_ID` unik untuk Anda:
   ```env
   STUDENT_ID=220411100067
   HOST_PORT=9034
   CONTAINER_PORT=9034
   ```
3. Build dan jalankan container:
   ```bash
   docker compose up -d --build
   ```
4. Akses aplikasi di browser: `http://localhost:9034` (atau `http://<IP_SERVER>:9034`).

### Opsi 2: Menggunakan `docker build` & `docker run` langsung

```bash
docker build -t slr-citation-graph .
docker run -d --name slr-graph-9034 -p 9034:9034 slr-citation-graph
```

Ganti `9034` dengan port yang dialokasikan untuk masing-masing mahasiswa.

---

## Menjalankan Secara Lokal (Tanpa Docker)

```bash
pip install -r requirements.txt

# (Opsional) Jalankan ekstraksi referensi lewat CLI:
python -m app.extract_cli --input data/hasil_gabungan.csv --out data

# Jalankan web server:
uvicorn app.main:app --host 0.0.0.0 --port 9034 --reload
```

Buka `http://127.0.0.1:9034`.

---

## Push ke Repositori GitHub

```bash
cd citation-graph-slr
git init
git add .
git commit -m "Initial commit: SLR Citation Graph & Co-Citation Analyzer (Dockerized)"
git branch -M main
git remote add origin https://github.com/<username>/<nama-repo>.git
git push -u origin main
```
