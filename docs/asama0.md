# Aşama 0: Benzer projeler ve vcan/vxcan okuması

Tarih: 29.12.2026. Okunan çekirdek sürümü: v7.2.

Bu aşamada yalnız kaynak kod ve belge okundu. **Hiçbir şey derlenmedi, çalıştırılmadı, ölçülmedi.**

## 1. Kısa sonuç

- **Fikir yeni değil.** Aynı hat modelini kuran projeler var. En yakını **qvcan**: QNX işletim sistemi için sanal CAN hattı; bit süresi, dolgu biti ve kimlik önceliği var.
- **Linux'ta kabaca benzeri zaten yapılabiliyor.** `vcan` ile `tc` birlikte kullanılınca hat hızı yaklaşık taklit edilebiliyor. Bu 2012'den beri yazılı.
- **Bulamadığım şey:** Linux çekirdeğinde SocketCAN arayüzü sunan, çok düğümlü, çerçeve süresini ve düğümler arası önceliği taklit eden bir modül. "Yok" demiyorum, "üç taramada da çıkmadı" diyorum (sınırları bölüm 5'te).
- **"Linux'ta ilk" denemez.** Kullanıcı programı olarak SocketCAN'e bağlanıp bunu kısmen yapan projeler var (IFS_vHIL, yes-carla-can-phy-emulator).

## 2. Farkımız (iki cümle)

> tvcan, Linux'ta her düğümü ayrı bir SocketCAN arayüzü olarak sunar ve hepsini, çerçeve süresini gerçek bitlerden hesaplayan ve hat boşalınca en küçük kimliği seçen ortak bir hatta bağlar; böylece `candump` gibi mevcut programlar değişmeden çalışır.
> Modelin gerçeğe ne kadar yakın olduğu, aynı trafik gerçek bir CAN hattında da ölçülerek sayıyla gösterilir.

Birinci cümle tasarım hedefi, ikincisi Aşama 5'in sözü. İkisi de henüz yapılmadı.

## 3. Benzer projeler

### En yakın olanlar

| Proje | Ne yapıyor | Bizden farkı |
|---|---|---|
| [qvcan](https://github.com/kbns2000/qvcan) | Sanal hat, düğümler arası öncelik, gerçek dolgu bitiyle süre, bus-off, hat yükü | QNX için, Linux'ta SocketCAN arayüzü yok. README'deki ölçümler QEMU içinde, gerçek CAN hattıyla karşılaştırma yazmıyor |
| [`vcan` + `tc`, CTU Prag raporu (2012)](https://carloop.github.io/community/can/socketcan-qdisc-final.pdf) | `vcan echo=1` ve `tbf` ile hızı sınırlıyor. Rapora göre "gerçek 1 Mbit CAN'a neredeyse benzer" | Her çerçeveyi sabit 128 bit sayıyor, boyu ve dolgu bitini hesaba katmıyor. Ayrı düğümler yok |
| [canforge](https://github.com/TheModelStudent/canforge) | Program içi sanal hatta süre ve öncelik | Çekirdekte değil. Dolgu bitinde hep en kötü durumu sayıyor |
| [cansim](https://github.com/gurmaan-singh/cansim) | Bit bit benzetim: öncelik, dolgu biti, CRC, hata sayaçları | Kendi içinde çalışan bir C++ programı |
| [IFS_vHIL](https://github.com/isc-fs/IFS-vHIL/blob/HEAD/models/renode/VhilCanBus.cs) | Renode benzetiminde öncelik, gerçek dolgu bitiyle tam süre, SocketCAN köprüsü | Süre sanal zamanda doğru, gerçek zamanda değil. Renode ve tanımlı kartlar gerekiyor |
| [wbcan](https://github.com/Quchaosheng/workbench-mobile-home-robot/tree/HEAD/kernel/wbcan) | Hata üretebilen sanal CAN çekirdek modülü | Tek arayüz, bit zamanlaması yok, arbitraj kaybı elle veriliyor |
| [yes-carla-can-phy-emulator](https://github.com/ramon-msf/yes-carla-can-phy-emulator) | `vcan0` ve `vcan1` arasında bit bit hat benzetimi (Rust) | Kullanıcı programı, 1 ms adımla çalışıyor. Yalnız `vcan1`'den gelen çerçeve modelden geçiyor |

### Çekirdekte zaten bulunan sanal sürücüler

| Sürücü | Ne işe yarıyor | Zamanlama taklidi |
|---|---|---|
| [`vcan`](https://github.com/torvalds/linux/blob/v7.2/drivers/net/can/vcan.c) | Tek arayüzlük yerel hat | Yok |
| [`vxcan`](https://github.com/torvalds/linux/blob/v7.2/drivers/net/can/vxcan.c) | İki uçlu tünel | Yok |
| [`dummy_can`](https://github.com/torvalds/linux/blob/v7.2/drivers/net/can/dummy_can.c) | `ip link ... bitrate` ayarını denemek için | Yok. Hızı kabul ediyor ama çerçeveyi hemen geri veriyor |
| [`virtio_can`](https://github.com/torvalds/linux/blob/v7.2/drivers/net/can/virtio_can.c) | Sanal makineye CAN aktarmak | Kelime aramasında (gecikme, öncelik, `hrtimer`) iz yok; baştan sona okumadım |

`dummy_can` bize yarar: hız ayarını alışılmış `ip link` biçiminde almak istersek örneği orada.

### Bunlardan çıkan iki sonuç

1. **`tc` yöntemi bizim kıyas noktamız olmalı.** Birisi "bunu `tc` ile yapamaz mıyım?" diye sorar. 500 kbit/s'de `tbf` her çerçeveye yaklaşık 256 µs verir. Oysa 11 bit kimlikli, 0 baytlık bir çerçeve dolgu biti hariç 47 bit, yani 94 µs sürer. Fark kâğıt üzerinde böyle; ölçülmesi gerek.
2. **qvcan'dan kod almıyoruz.** Lisansı Apache-2.0, bizimki GPL-2.0; ikisi genel kabule göre bağdaşmıyor. Modelini okuyup fikir edinebiliriz.

## 4. vcan.c ve vxcan.c ne yapıyor?

Önce iki kavram:

- **`skb`**: çekirdeğin bir çerçeveyi taşıdığı paket. Her `skb` tam bir kez bırakılmalı. Unutulursa bellek sızar, iki kez bırakılırsa çekirdek bozulur.
- **`net_device`**: bir ağ arayüzü (`vcan0` gibi).

### vcan.c (212 satır)

**Gönderme, `vcan_tx` (satır 86-131).** Program çerçeve yollayınca çekirdek bunu çağırır:

1. Çerçeve geçersizse atılır.
2. Gönderilen paket ve bayt sayaçları artar.
3. `echo` kapalıysa (varsayılan) çerçeve **bırakılır ve iş biter**.
4. `echo` açıksa çerçeve `vcan_rx` ile alıcılara verilir.

Üçüncü adım şaşırtıcı: sürücü çerçeveyi çöpe atıyor, peki `candump` nasıl görüyor? Cevap `vcan.c`'de değil, [`af_can.c`](https://github.com/torvalds/linux/blob/v7.2/net/can/af_can.c) içindeki `can_send`'de. Sürücü "geri vermeyi ben yaparım" (`IFF_ECHO`) demiyorsa, CAN çekirdeği bir kopya çıkarıp kendisi dağıtıyor.

**Bizim için anlamı:** tvcan `IFF_ECHO` demek zorunda. Demezse çekirdek kopyayı hemen dağıtır, bizim gecikmemiz aynı arayüzü dinleyenlere hiç yansımaz.

**Kurulum, `vcan_setup` (satır 170-188).** Arayüzün türünü CAN yapar. `tx_queue_len = 0`: bekleme kuyruğu yok, çünkü beklemeye gerek yok. Bizde hat dolu olacağı için kuyruk gerekecek.

**Kayıt (satır 190-212).** Modül yüklenince "vcan" türü çekirdeğe tanıtılır, `ip link add type vcan` bu sayede çalışır. Modül kaldırılınca tür silinir.

**Dosyada olmayanlar:** zamanlayıcı, bit hızı, kimlik karşılaştırması ve sürücünün kendi kilidi. Kilit yok, çünkü düğümlerin paylaştığı bir hat nesnesi yok.

### vxcan.c (341 satır)

İki arayüzü boru gibi bağlar: birinden giren diğerinden çıkar.

**Eşini bilmek (satır 34-36).** Her arayüz, eşinin adresini (`peer`) tutar.

**Gönderme, `vxcan_xmit` (satır 38-97):**

1. Eş aranır. Yoksa çerçeve atılır.
2. Çerçevenin kopyası çıkarılır, aslı bırakılır.
3. Kopyanın sahibi "eş arayüz" yapılır.
4. `netif_rx` ile eşin alıcılarına verilir. Bekletme yok.

**`rcu` nedir?** Biri eşi okurken bir başkası arayüzü silebilir. `rcu_read_lock` ile `rcu_read_unlock` arasında eşin belleği geri verilmez, böylece silinmiş belleğe dokunulmaz.

**Oluşturma ve silme (satır 203-302).** İki arayüz birlikte doğar, birlikte silinir. Oluşturma yarıda kalırsa ilk yapılan geri alınır (`goto unregister_network_device`).

**Güncel sürümde değişiklik var.** `master` dalında silme bölümü değişmiş: eş artık tek adımda alınıp boşaltılıyor ve arayüze tutulan referans izleniyor. Aşama 1'de örnek alırken güncel hali kullanmak daha doğru.

### tvcan ile karşılaştırma

| | vcan | vxcan | tvcan (hedef) |
|---|---|---|---|
| Düğüm | Tek arayüz | Tam iki | İstenen sayıda |
| Teslim | Hemen | Hemen | Çerçeve süresi dolunca |
| Öncelik | Yok | Yok | Küçük kimlik kazanır |
| Bekleme kuyruğu | Yok | Yok | Var |
| Paylaşılan veri | Yok | Eşin adresi | Ortak hat, kilit gerekir |

`vcan` bize iskeleti, `vxcan` arayüzleri birbirine bağlamayı öğretiyor. Zamanlayıcı ve kilit kısmının örneği ikisinde de yok; en zor yer orası.

### Kendin bakarken

1. `vcan_tx`'te `skb`'nin izini sür: her `return`'den önce tam bir kez bırakılıyor ya da devrediliyor mu?
2. `vxcan_xmit`'te aynı soruyu `oskb` (asıl) ve `skb` (kopya) için ayrı ayrı sor.
3. `can_send`'de `newskb` ne zaman oluşuyor, hata olursa kim bırakıyor?

## 5. Taramanın sınırları

- GitHub'da 12 arama yapıldı, yalnız depo adı ve açıklamasına bakıldı. Kod içi arama 30.12.2026'da ayrıca yapıldı; çekirdek çatalları ve yan dallar kapsam dışı kaldı. Web aramaları da yapıldı.
- linux-can listesine ikinci taramada `marc.info` üzerinden bakıldı. Fikir daha önce konuşulmuş: [2017'de](https://marc.info/?l=linux-can&m=149362533729721&w=2) `vcan`'a sanal bit hızı önerilmiş, [yanıt](https://marc.info/?l=linux-can&m=149363310831201&w=2) "kuyruk disiplini (`tc`) kullanabilirsin" olmuş. [2020'de](https://marc.info/?l=linux-can&m=160599142327346&w=2) yeniden sorulmuş. Netdev listesi ayrıca taranmadı.
- Diğer projeler README'lerinden tanındı, iddiaları denenmedi. qvcan'ın hat modeli dosyasının bir bölümüne de bakıldı.
- Ticari araçlar, akademik makaleler ve ns-3/OMNeT++ ayrıntılı taranmadı.
- **Rust:** ana çekirdeğin `rust/kernel/net` klasöründe yalnız `netlink` ve `phy` var, CAN katmanı yok. C kararı geçerli.

## 6. Kararlar

1. **Benzeri olsa da devam ediliyor** (karar verildi). Fark "ilk biz yaptık" değil, "Linux'ta mevcut programlarla çalışıyor ve gerçek hatla karşılaştırıldı" olur. Bu yüzden Aşama 5 vazgeçilmez.
2. **Her sanal ECU ayrı bir arayüz kullanır** (karar verildi): `tvcan0`, `tvcan1`, ... Bütün kimlikler tek arayüzden yollanırsa hepsi tek düğüm sayılır ve aralarında öncelik yarışı olmaz. Trafik üretecinin de birden çok arayüzü desteklemesi ya da ECU başına bir kopya çalıştırılması gerekir.
3. **`tc` ile kıyas** (açık). Öneri: Aşama 2'de, sanal makinede aynı trafik `vcan` + `tbf` ile de ölçülsün.
4. **Aynı düğümde bekleyen mesajların sırası** (karar verildi): küçük kimlik önce çıkar. Dayanak: [AUTOSAR CanIf](https://www.autosar.org/fileadmin/standards/R25-11/CP/AUTOSAR_CP_SWS_CANInterface.pdf) belgesinde SWS_CANIF_00070, tamponda bekleyen mesajların öncelik sırasıyla gönderilmesini istiyor. Linux'un gerçek kart sürücüleri ise genelde geliş sırasını koruyor (örnek: `bxcan.c`, `c_can`). Gerçek hatla karşılaştırırken (Aşama 5) bu fark hesaba katılmalı; gerekirse geliş sırası ayrı bir seçenek olur.
