# Google Drive untuk English Notes

English Notes menyimpan riwayat di SQLite Tencent. Broker Google Drive berjalan lewat socket Unix di host. Container tracker tetap berada di jaringan internal. Broker memverifikasi akun pribadi `oscarmsinaga@gmail.com`, nama ekspor, MIME, dan ID folder induk pada setiap operasi terkait. Broker tidak bisa membuat folder, mengubah sharing, atau menghapus file. OAuth refresh token dimuat melalui systemd credentials dan tidak masuk ke container, Git, maupun konteks AI.

## Otorisasi akun pribadi

1. Pada project Google Cloud pribadi, aktifkan **Google Drive API** dan buat OAuth client jenis **Desktop app**. Atur consent untuk akun pribadi yang benar. Jika OAuth app memakai mode **Testing**, refresh token dengan scope Drive bisa kedaluwarsa setelah tujuh hari. Gunakan kebijakan Google yang sesuai untuk pemakaian berkelanjutan.
2. Unduh OAuth client JSON ke komputer pribadi. Pada komputer itu, jalankan perintah berikut dari checkout English Notes. Browser harus dibuka di komputer yang sama dengan skrip karena callback memakai loopback.

   ```sh
   python -m venv .drive-auth
   .drive-auth/bin/python -m pip install google-auth-oauthlib
   .drive-auth/bin/python deploy/tencent/authorize_drive.py /path/to/client.json ~/english-notes-oauth.json
   ```

   Di Windows, gunakan `.drive-auth\Scripts\python.exe`. Skrip membuka layar persetujuan Google, memeriksa akun, dan menyimpan file dengan izin privat. Scope Drive diperlukan untuk membaca dan mengarsipkan file yang dibuat atau diunggah oleh ChatGPT di luar aplikasi. Scope `drive.file` sendiri tidak memberikan akses terhadap file tersebut tanpa otorisasi per file. Pembatasan folder diterapkan di broker.
3. Transfer file hasil ke home akun SSH Tencent lewat SCP atau SFTP dengan izin pengguna saja. Lewat SSH, instal file sebagai root. Jangan menempelkan isi file atau token ke chat maupun ke perintah.

   ```sh
   chmod 600 ~/english-notes-oauth.json
   sudo install -d -m 0700 /etc/oscar-english-notes-drive
   sudo install -m 0600 -o root -g root ~/english-notes-oauth.json \
     /etc/oscar-english-notes-drive/oauth.json
   ```

4. Buka **ChatGPT Voice Practice → Progress & references → Check Google Drive connection**. Bila socket belum dipasang, operator Tencent perlu menjalankan prosedur pemasangan di bawah. Setelah pengecekan sukses, hapus salinan transfer dari home server dan simpan salinan pemulihan dengan aman di komputer pribadi bila diperlukan.

Dokumentasi Google mengenai [OAuth untuk desktop](https://developers.google.com/identity/protocols/oauth2/native-app) dan [scope Drive API](https://developers.google.com/workspace/drive/api/guides/api-specific-auth).

## Pemasangan di Tencent

Gunakan checkout yang cocok dengan revisi image yang dipush. Verifikasi Python host dapat mengimpor `requests`. Pasang broker dan unit berikut dari direktori `English_Tracker_App`.

```sh
sudo install -d -m 0755 /srv/oscar/english-notes-drive
sudo install -m 0644 deploy/tencent/drive_gateway.py /srv/oscar/english-notes-drive/drive_gateway.py
sudo install -d -m 0750 -o root -g oscar-job-ai /srv/oscar/workspaces/english-notes/state/.drive
sudo install -D -m 0644 deploy/tencent/oscar-english-notes-drive.sysusers /etc/sysusers.d/oscar-english-notes-drive.conf
sudo systemd-sysusers /etc/sysusers.d/oscar-english-notes-drive.conf
sudo install -m 0644 deploy/tencent/oscar-english-notes-drive.socket /etc/systemd/system/
sudo install -m 0644 deploy/tencent/oscar-english-notes-drive@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now oscar-english-notes-drive.socket
```

Simpan backup SQLite dengan API backup SQLite sebelum menukar image. Gunakan registrasi ACC `english-notes` dan prosedur provisioning workspace **stopped**. Biarkan Start dan Stop melalui ACC. Pemasangan tidak memerlukan port publik baru.

Saat image baru dibuka untuk pertama kali, mekanisme `metadata.create_all` menambahkan tabel `external_learning_sessions` dan `learning_drive_sync`. Tabel lama tetap sama. Entri hasil tetap berada di `practice_entries`, dengan referensi opsional ke `study_sessions`, `tutor_practices`, dan `vocabulary`.

## Rollback dan pemulihan

- Kembalikan image dan manifest/catatan katalog sebelumnya mengikuti backup rollout ACC. Image sebelumnya dapat membuka database yang sudah mempunyai kedua tabel baru. Riwayat Journal dan waktu belajar tetap tersedia. Simpan database saat ini sebelum mempertimbangkan pemulihan backup karena pemulihan mengembalikan seluruh riwayat ke waktu backup.
- Jika hanya perlu memutus Drive, nonaktifkan socket broker dan cabut akses OAuth di akun Google. Fitur salin konteks dan impor JSON lokal tersedia melalui image baru. Broker membaca kredensial pada setiap koneksi sehingga penggantian file OAuth tidak perlu restart English Notes.
- ID ekspor yang sudah disimpan broker berada di `/var/lib/oscar-english-notes-drive`. Broker memperbarui file yang sama, menolak file yang sudah dipindahkan, dan menolak nama ekspor yang ambigu. Jika file laporan gagal dipindahkan sesudah penyimpanan, gunakan **Retry Drive archive**. Pengulangan tidak menambah waktu belajar atau membuat entri Journal tambahan.
