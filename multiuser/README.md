# Anki Çok Kullanıcılı

[Anki](https://github.com/ankitects/anki) forku: tarayıcıdan girilen, sınıflı ve çok
kullanıcılı sürüm. Kartları Anki'nin kendi motoru (`anki` paketi) zamanlar. Orijinal
dosyalara dokunulmaz, eklenen her şey bu klasördedir.

## Kim ne yapar?

| | Talebe | Öğretmen | Yönetici |
| --- | --- | --- | --- |
| Kart çalışmak, kendi istatistiğini görmek | Evet | Evet | Evet |
| Kart eklemek, düzenlemek, dosya yüklemek | Hayır | Kendi hesabında | Kendi hesabında |
| Sınıfa `.apkg` dağıtmak, çalışmaları incelemek | Hayır | Kendi sınıflarında | Bütün sınıflarda |
| Giriş kartı basmak, talebe parolası sıfırlamak | Hayır | Kendi sınıflarında | Herkes için |
| Hesap ve sınıf açmak, görev vermek | Hayır | Hayır | Evet |

- Dağıtılan deste sınıftaki herkesin hesabına kopyalanır, herkesin tekrar takvimi ayrıdır.
  Sınıfa sonradan gelen, uygulamayı ilk açışında desteleri alır.
- Dağıtımı durdurmak, alanların kartlarını silmez.
- Öğretmen her talebenin kart sayısını, süresini, çalıştığı gün sayısını, hatırlama
  yüzdesini ve son çalışmasını, sınıfın da en çok unuttuğu kartları görür. Sayılar bütün
  çalışmayı kapsar. Kart metni yalnız sınıf destelerinden gösterilir.

## Kurulum

[uv](https://docs.astral.sh/uv/) gerekir. Anki'yi derlemek gerekmez.

```sh
cd multiuser
uv sync
uv run python -m anki_multiuser create-admin yonetici
uv run python -m anki_multiuser serve
```

Ardından <http://127.0.0.1:8090> adresini açın.

### Kişileri toplu almak

```sh
uv run python -m anki_multiuser import-people kisiler.json
```

Dosya biçimi `anki_multiuser/people.py` içinde yazılıdır. Hesaplar parolasız açılır ve
parola verilene kadar giriş yapılamaz. Talebelere sınıf sayfasındaki "Giriş kartları",
öğretmenlere Kullanıcılar sayfasındaki "Parola ver" ile geçici parola verilir. Komut
yeniden çalıştırılabilir: adlar ve sınıflar güncellenir, dosyadan çıkanlar silinmez.

## Ayarlar

| Ortam değişkeni | Varsayılan | |
| --- | --- | --- |
| `ANKI_MU_DATA` | `data` | Hesapların ve koleksiyonların klasörü |
| `ANKI_MU_HOST`, `ANKI_MU_PORT` | `127.0.0.1`, `8090` | Dinlenecek adres |
| `ANKI_MU_SECURE_COOKIES` | `0` | HTTPS arkasında `1` yapın |
| `ANKI_MU_TRUSTED_PROXY` | | Ters vekilin IP adresi, örneğin `127.0.0.1` |
| `ANKI_MU_STUDENT_PICKER` | `0` | `1` ise talebeler parolasız, adını seçerek girer. Adresi bilen herkes bir talebenin hesabını açabilir, bu yüzden bu hesaplarda silme ve ayar değiştirme kapanır |
| `ANKI_MU_MAX_UPLOAD_MB` | `250` | En büyük dosya |
| `ANKI_MU_APP_NAME` | | Görünen ad |
| `ANKI_MU_SOURCE_URL` | | Alttaki kaynak kodu bağlantısı |

### Başka sistemin parolasıyla giriş

Dışarıdan alınan hesaplar, geldikleri sistemin parolasıyla girebilir. `ANKI_MU_EXTERNAL_LOGIN_SOCKET`
bir Unix soketini, `ANKI_MU_EXTERNAL_LOGIN_PREFIX` hangi hesapları kapsadığını (`okul:ogretmen:`),
`ANKI_MU_EXTERNAL_LOGIN_NAME` ekranda görünecek adı belirler. Soketi dinleyen yardımcıyı siz
yazarsınız, biçimi `anki_multiuser/external_login.py` içindedir. Parola burada saklanmaz.

## İşletirken

- Tek süreç çalıştırın. Anki koleksiyonları aynı anda tek süreç açabilir.
- İnternete yalnız HTTPS sunan bir ters vekil arkasında açın.
- Yedek için sunucuyu durdurup veri klasörünün tamamını kopyalayın.
- Gün, sunucunun saat dilimine göre değişir.
- Masaüstü ve telefon Anki uygulamalarıyla eşitleme yoktur. Deste `.apkg` ile taşınır.

## Sunucuya kurmak

`deploy/` klasöründe systemd servisi, gece yedeği ve örnek Caddy ayarı vardır. Servis
ayrı bir kullanıcıyla ve yalnız kendi veri klasörüne yazabilecek biçimde çalışır.

```sh
# Mac'te: bağımlılık listesini çıkarın, bu klasörü sunucuda /opt/anki-multiuser/app içine kopyalayın
uv export --frozen --no-dev --no-emit-project -o requirements.txt

# Sunucuda, root olarak
useradd --system --home /var/lib/anki-multiuser --shell /usr/sbin/nologin anki-multiuser
python3 -m venv /opt/anki-multiuser/venv
/opt/anki-multiuser/venv/bin/pip install --no-deps --require-hashes \
    -r /opt/anki-multiuser/app/requirements.txt
cp /opt/anki-multiuser/app/deploy/*.service /opt/anki-multiuser/app/deploy/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now anki-multiuser anki-multiuser-yedek.timer
```

Yedekler `/var/backups/anki-multiuser` altında 14 gün tutulur.

## Güvenlik

- Kart içeriği JavaScript içerebilir. Bu yüzden ayrı kökenli, ağa çıkamayan bir çerçevede
  gösterilir: oturuma, sayfaya ve API'ye erişemez. Çerçeveye `allow-same-origin` eklemeyin.
- Anki motorunun yalnız `BACKEND_CALLS` listesindeki çağrıları açıktır. Dosya yolu ya da
  adres alan çağrıları listeye eklemeyin. LaTeX çalıştırılmaz.
- Yetkiler sunucuda denetlenir, ekranda gizlemek yalnız kolaylıktır.

## Geliştirme

```sh
uv run pytest
uv run ruff check . && uv run mypy --config-file= anki_multiuser
```

## Lisans

AGPL-3.0 veya sonrası, Anki ile aynı. Uygulamayı ağ üzerinden başkalarına açarsanız
değiştirdiğiniz kaynağı onlara sunmanız gerekir, alttaki bağlantı bunun içindir. Baloo 2
yazı tipi SIL Open Font License ile gelir (`anki_multiuser/static/fonts`).
