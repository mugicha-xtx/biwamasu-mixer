<p align="center">
  <img src="images/logo.png" alt="Biwamasu Mixer" width="400">
</p>

# Biwamasu Mixer

> **English**: Architecture & USB PID notes: **[English Summary](#english-summary)** ｜ BOM & pin-to-pin wiring: **[hardware/README.md](hardware/README.md)** ｜ The **[Web Setting Tool](https://mugicha-xtx.github.io/biwamasu-mixer/)** has an **`EN`** toggle (top right). For full assembly & Windows/OBS setup steps, translate this page with your browser or pass it to an AI assistant (personal DIY project; no individual support).

**（🚧現在、オープンソース用USB PIDの取得待ち中のため、Releasesへの配布ZIP公開はしていません。配布ZIP公開はPIDが取得できるまでお待ちください。）**

**Biwamasu Mixer**は、Switch2の音とPCの音をUSBで取り込み、マイコンで低遅延ミックスして3.5mm出力で聴ける、オープンソースの自作オーディオミキサーです。市販のマイコン基板をはんだ付け不要で繋いで組めます。

> **Web設定ツール**：[**Biwamasu Mixer Web設定ページ**](https://mugicha-xtx.github.io/biwamasu-mixer/)（PCのChrome / Edge等で開きます）

![Biwamasu Mixer 音声の流れ](images/audio-flow.svg)

↑draw.ioで作った図

- 材料費：8000~9000円くらい
- ミキサー通過によるPC音･Switch2音の遅延：約5ms
- Switch2からはUSBヘッドホンとして認識される為、対応ソフトなら「ヘッドホンのサラウンド効果」が使えます
- OBSには無加工のSwitch2ゲーム音を別系統で渡せます
- 簡単組み立て はんだ付け不要
- ウェブサイト(WebHID)で設定変更可能 設定ソフトのダウンロード不要（[WebHIDとは？](#faq-webhid)）
- 専用ドライバ・常駐ソフト不要 プラグアンドプレイ
- Web設定ページの外部通信なし 
- ミキサー本体に設定データの保存可能（最大6プロファイル）
- PCからSwitch2側にマイク音を送る事も出来ます

<details>
<summary>(折りたたみ) ソースからビルドする人・回路図を見たい開発者向け案内（普通に使う人は見なくても大丈夫です）</summary>

> [!NOTE]
> **開発者向け資料**  
> - **ソースからのビルド手順・USB VID/PID設定**：[docs/USB_PID_APPLICATION.md](docs/USB_PID_APPLICATION.md)（MIT License／仮ID `0xCAFE` の誤配布を防ぐため初期値の `include/usb_ids.h` は `0x0000` でコンパイルブロックしています）  
> - **回路ブロック図・部品表・ピン配線仕様（英語）**：[hardware/README.md](hardware/README.md)

</details>

<table>
<tr><th align="left">目次</th></tr>
<tr><td>

- [はじめに・注意事項（必ず読んでください）](#cautions)
- [買ってくるものリスト](#買ってくるものリスト)
  - [必須パーツ](#必須パーツ)
  - [オプション（ノイズが気になったら後から追加）](#オプションノイズが気になったら後から追加)
- [ファームウェアのダウンロードと書き込み](#ファームウェアのダウンロードと書き込み)
  - [1. GitHub Releasesから配布ZIPをダウンロードして解凍する](#fw-step1)
  - [2. Pico①（Switch2側）への書き込み](#fw-step2)
  - [3. Pico②（PC側）への書き込み](#fw-step3)
- [組み立て・配線手順](#組み立て配線手順)
  - [⚠️ 絶対守ってほしい注意点（ショート防止）](#wiring-caution)
  - [1. Pico OmnibusにPC側（Pico②）とPico Audio Packを挿す](#wiring-step1)
  - [2. Switch2側（Pico①）とOmnibusをジャンパ線3本で繋ぐ](#wiring-step2)
  - [3. ケース等に収めてUSBケーブルを繋ぐ](#wiring-step3)
- [使い方](#使い方)
  - [1. Switch2側の設定](#usage-step1)
  - [2. WindowsとOBSの設定](#usage-step2)
  - [3. 音量とイコライザー（EQ）の設定](#usage-step3)
  - [ファームウェアをアップデートするとき](#fw-update)
- [マイク（Discord通話・配信・Switch2「ゲームチャット」）を併用する場合の繋ぎ方](#mic-guide)
- [よくある質問（FAQ）](#よくある質問faq)
- [ライセンス・著作権表示](#license)
- [English Summary](#english-summary)

</td></tr>
</table>

---

<a id="cautions"></a>
## はじめに・注意事項（必ず読んでください）
- ⚠️このミキサーは個人の電子工作であり、任天堂および各機器メーカーとは全く関係ありません！⚠️
- このミキサーは、3.5mmヘッドホンプラグの有線接続専用です。**USB接続のヘッドホンや、アナログ音声ケーブルを挿せないワイヤレスイヤホン/ワイヤレスヘッドホンでは使えません。**（※ワイヤレス機でも3.5mm有線接続に対応している機種なら有線で使えます。例:WH-1000XM6,INZONE H9 IIなど）
- 自分のWindows11環境でしか動作確認を取っていないので、環境によってはうまく動かないかもしれません。
- 配布したプログラムを使ったことにより何らかの悪影響が生じたり、折角材料を買って作ったミキサーがうまく動かなかったりしても、僕は一切サポートしたり責任を負ったりできません。ご了承下さい。
- このミキサーのソースコードやWebHIDは全てバイブコーディングで作っています。
- このミキサーはMITライセンスで公開しているので、二次配布や改造したファイルを配布したりする際は、著作権表示（`Copyright (c) 2026 mugicha_xtx`）とライセンス表記を記載したままにしておくようにしてほしいです。よろしくおねがいします。
- 解説がかなり雑です、すみません。もし配線や設定で分からないところがあったら、このページのリンクをご自宅のChatGPTやClaudeやGeminiに渡して質問したり解説してもらったりするのがおすすめです。

---

<details>
<summary>(折りたたみ) パーツを買う前に：市販のミキサー（Yamaha ZG02など）を買った方がいいケース</summary>

すでにPC用のマイクと有線イヤホンを持っていて「**1万円以下で済ませたい**」「**11バンドパラメトリックEQをかけたい**」「**PC音とミックスして聴きつつOBSには無加工のSwitch2ゲーム音だけを渡したい**」という僕みたいな人にはこの自作ミキサーが向いていますが、以下に当てはまる人は**Yamaha ZG02**（実売2.0万〜2.6万円前後、Switch2 USB接続対応）などの市販ゲーミングミキサーを買った方が結果的に安上がりで快適です。

- **外部ヘッドホンアンプやXLRマイク用インターフェースを新しく買い足す必要がある人**（合計額が市販ミキサーを超えます。ZG02ならXLR端子・ファンタム電源・十分な出力のアンプ・物理つまみが1台に入っています）
- **4極プラグのゲーミングヘッドセットを1本でそのまま挿してボイチャしたい人**（このミキサー自体にはマイク端子がありません）
- **11バンドの細かいパラメトリックEQや、OBSへの無加工ゲーム音の単独分離が不要な人**
- **むき出し基板の取り扱いや自己責任の電子工作を避けたい人**

</details>

## 買ってくるものリスト

以下の市販パーツを揃えます（はんだ付け・プリント基板の自作は不要です）。

- **買う店**：マイコン基板類（1〜3）とジャンパ線（4）は、**秋月電子通商・千石電商（実店舗・公式通販）やスイッチサイエンス公式通販**などの電子部品ショップでまとめて買うのがおすすめです。Amazonではマーケットプレイスの割高な出品（正規価格の1.5〜2倍くらい）になっていることが多いので気をつけてください。USBケーブルやオプション品はAmazonや家電量販店、ケースは100均などで揃います。
- **材料費の目安**（電子部品ショップの正規価格で揃えた場合）
  - 基本構成：**約8000~9000円**
  - ノイズ対策を追加する場合：**＋約1000円~3000円**

### 必須パーツ
1. **Raspberry Pi Pico 2 H × 2個**（目安：1個1,200〜1,350円前後）
   - Switch2側・PC側ともに「**Pico 2 H（RP2350）**」を使ってください。
   - 似た名前の機種がたくさんあります。「Pico 2」「Pico 2 W」「Pico 2 WH」「Pico H」などと間違えないよう必ず確かめてから買ってください。
2. **Pimoroni Pico Omnibus（Dual Expander） × 1個**（目安：1,700〜1,900円前後）
   - ブレッドボードの代わりに使うPico用の分岐ボードです。PC側のPico 2 HとPico Audio Packを挿すだけで繋がるので、配線を減らしてコンパクトに組めます。
3. **Pimoroni Pico Audio Pack（型番：PIM544） × 1個**（目安：3,200〜3,500円前後）
   - DACとヘッドホンアンプが内蔵された音声出力ボードです。
   - だいたいのイヤホンやヘッドホンは問題なく動かせますが、小型基板なのでアンプの出力は控えめです。平面駆動型など高い出力が要るヘッドホンでは、別途ヘッドホンアンプが必要になる場合があります。
   - 基板上の小さいゲイン切替スイッチは、基本は **`LO GAIN`** 側にしておきます。
4. **短いメス-メス ジャンパワイヤ × 3本**
   - 両端とも針が出ていないソケット（穴）になっている、メス-メスのタイプを使ってください（オス-オスやオス-メスはNG）。
   - できれば**20cm以下のもの**が望ましいです。ノイズを拾いやすい長いものを使うのは避けたほうがいいとおもいます。(知らんけど)
5. **データ通信対応のMicro-USBケーブル × 2本**
   - USB Type-Cではなく、台形っぽい端子の「**USB Micro-B**」ケーブルを使います。反対側は繋ぐポートに合わせてUSB-AまたはUSB-Cを選んでください（ドック横やPCに繋ぐならUSB-A ↔ Micro-Bが無難です）。
   - **充電専用ケーブルは使えません**。通信対応品を使ってください。基板がとても軽く引っ張られると落下しやすいので、少し長めのケーブルがおすすめです。
6. **ケース（100均の収納箱、または紙箱など）**
   - 基板のピンがむき出しのまま互いや周囲の金属に触れると、ショートしてSwitch2やPCが壊れる恐れがあります。金属製でない仕切り付きの入れ物に入れて使うのがおすすめです。
   - 僕はCanDoで売ってた**仕切り付き収納スタンド**（山田化学「デスクラボ プチポケット」No.452、110円）を使っています。上段に`Pico①`・下段にそれ以外を入れています。

### オプション（ノイズが気になったら後から追加）
7. **アッテネーター、ボリューム付き延長コードなど × 1個**（ヒスノイズ対策）
   - 感度の高いイヤホンを`PHONES`に挿して音量を絞ったときの「サッー！(迫真)」という微弱なホワイトノイズが気になる場合だけ間に挟みます（外部アンプ等を`LINE OUT`に繋ぐ場合は不要です。詳しくは[FAQ](#よくある質問faq)参照）。
8. **ADuM3160搭載USBアイソレータ（USB Full-Speed 12Mbps対応品） × 1個**（グランドループノイズ対策）
   - キャプボ併用環境などで、GPU負荷時に「ジー／ブーン」というノイズが乗る場合だけSwitch2ドック側に挟みます（`1.5Mbps / 12Mbps`切替スイッチ付きの場合は`12Mbps`側にします）。

<details>
<summary>(折りたたみ) 上級者向け補足：オンボードアンプ無しのI2S DACモジュールでの代替について（未検証・サポート外）</summary>

すでに外部ヘッドホンアンプやオーディオインターフェースを持っていてオンボードアンプが不要な場合、**`PCM5102A`などを搭載したMCLK不要の3線式I2S DACモジュール**（ライン出力専用）で代用すれば、基板代を2〜3000円ほど抑えられる可能性があります。ただしピン配線の確認やブレッドボード配線・場合によってははんだ付けが必要になるため、自力で対処できる人向けです。

- **ファームウェアのI2S出力仕様**（`firmware/rx-mixer/i2s_out.pio`, `main.c`）：
  - フォーマット：標準Philips I2S（32-bit signed stereo / 48kHz / `64fs` = `BCK 3.072 MHz`、MCLK出力なし）
  - `Pico②`信号ピン：`GP9`（12番）= `DATA`（`DIN`）、`GP10`（14番）= `BCK`、`GP11`（15番）= `LRCK`（`WS` / `LCK`）
  - ミュート制御ピン：`GP22`（29番）= 起動・BOOTSEL遷移時は`LOW (0V)`でミュート、通常動作時は`HIGH (3.3V)`を維持（`PCM5102A`の`XSMT`端子と同極性）
- 作者環境ではPimoroni Pico Audio Pack以外での実機検証は行っておらず、動作保証はできません。

</details>

---

## ファームウェアのダウンロードと書き込み

配線を組む前に、まず基板単体の状態で1台ずつプログラム（ファームウェア）を書き込んでおきます。**あとで見分けがつくよう、USB端子の銀色の部分などに「① Switch2」「② PC」と書いたテープや付箋を貼っておく**のがおすすめです。

<a id="fw-step1"></a>
### 1. GitHub Releasesから配布ZIPをダウンロードして解凍する
- [**最新版の配布ページ（GitHub Releases）**](https://github.com/mugicha-xtx/biwamasu-mixer/releases/latest)の`Assets`欄から **`biwamasu-mixer-release.zip`** をダウンロードして解凍します。（※`Source code (zip)`や緑ボタンの「Code → Download ZIP」はソースコード用のため、書き込む`.uf2`ファイルは入っていません）

<a id="fw-step2"></a>
### 2. Pico①（Switch2側）への書き込み
- 新品のPico 2 Hを1台だけ、Micro-USBケーブルでPCに繋ぎます（新品なら挿すだけで`RP2350`ドライブが開きます。すでに書き込み済みの基板は、白い`BOOTSEL`ボタンを押しながら繋ぎます）。
- 開いたドライブに、解凍したフォルダの **`biwamasu-mixer-tx.uf2`**（Switch2側用）をドラッグ＆ドロップで入れます。
- コピーが終わると自動で再起動してドライブが消えます。仕様なので問題ありません。PCから抜いて「① Switch2」と目印を貼っておきます。

<a id="fw-step3"></a>
### 3. Pico②（PC側）への書き込み
- もう1台のPico 2 Hも同じようにPCへ繋ぎ、今度は **`biwamasu-mixer-rx.uf2`**（PC側用）をドラッグ＆ドロップで入れます。
- 再起動が終わるとWindowsに「Biwamasu Mixer」として認識されます。「② PC」と目印を貼って、いったんUSBケーブルを抜いて組み立てに進みます。

> あとから新しいファームウェアへ更新するときは、ケースを開けてボタンを押さなくてもブラウザから更新できます（手順は[「ファームウェアをアップデートするとき」](#fw-update)を参照）。

---

## 組み立て・配線手順

![Biwamasu Mixer 全体配線](images/overview.jpg)

**必ずUSBケーブルをすべて抜いた状態**で作業してください。

<a id="wiring-caution"></a>
### ⚠️ 絶対守ってほしい注意点（ショート防止）
- **Pico Omnibusの3つのスロットは、5V電源（VBUS）を含め40本のピンの対応するピン同士が基板内部で直結されています。**
- **Switch2側（`Pico①`）の基板は、もう一方のPicoやOmnibusの空きスロットには絶対に挿したり触れさせたりしないでください！！**（Switch2側とPC側の5V電源がぶつかって逆流・ショートを起こし、最悪の場合Switch2やPCのUSB端子が壊れます）
- 基板をOmnibusに挿すときは、必ず**Omnibusのプリントと基板の向きを揃えて**挿してください。逆向きに挿すと故障します。

<a id="wiring-step1"></a>
### 1. Pico OmnibusにPC側（`Pico②`）とPico Audio Packを挿す
1. **Omnibusの中央ソケット**に**PC側**（`Pico②`）を、Omnibus側の「USB」の文字とUSB端子の向きを揃えて（上向きにして）奥までしっかり挿します。
2. **Omnibusの右側スロット**（`DECK 2`）に**Pimoroni Pico Audio Pack**を、裏面の「USB」の文字を上（表から見てイヤホン穴2つが右側を向く向き）にして奥までしっかり挿します。
   - 右側（`DECK 2`）に挿すとイヤホン端子が右外側を向いて邪魔になりません。基板内部で繋がるため、ここのジャンパ線は不要です。
3. Audio Pack基板の小さいスイッチが **`LO GAIN`** 側になっているか確認します。

<a id="wiring-step2"></a>
### 2. Switch2側（`Pico①`）とOmnibusをジャンパ線3本で繋ぐ
![Omnibus側のジャンパ線3本接続アップ](images/wiring-2-omnibus.jpg)

![Pico①裏面のジャンパ線3本接続アップ](images/wiring-2-pico1.jpg)

外に置いた**Switch2側**（`Pico①`）と**Omnibus左側の空きスロット**（`DECK 1`）を、メス-メスのジャンパワイヤ3本で繋ぎます（Switch2本体の「ゲームチャット」へマイク音声を送らない場合は、下の表の**①と③の2本だけ**でも動きます）。

**1番目と2番目だけ入れ替えてクロス**させ、3番目のGNDはそのまま3番目同士を繋ぎます。

| 繋ぐ線（写真の色例） | `Pico①`（Switch2側）の挿す場所 | 向き | Omnibus空きスロット（`DECK 1`の内側・`Pico②`寄りの列）の挿す場所 |
|---|---|---|---|
| **① ゲーム音声線（画像 赤色）** | `GP2`がある列の**USB側から1番目**のピン（`GP0`） | ──▶ | USB端子側（上の写真の右端）から**2番目**の **`1`** と書いてあるピン（`GP1`） |
| **② マイク逆送線（画像 緑色）** | `GP2`がある列の**USB側から2番目**のピン（`GP1`） | ◀── | USB端子側（上の写真の右端）から**1番目**の **`0`** と書いてあるピン（`GP0`） |
| **③ GND・基準線（画像 白色）** | `GP2`がある列の**USB側から3番目**のピン（`GND`） | ── | USB端子側（上の写真の右端）から**3番目**の**白いマイナス枠**`[-]`のピン（`GND`） |

- **`Pico①`側の見つけ方**：ピンが出ている裏面を見ると、端から1〜3番目の文字が黒いプラスチックで隠れていて、4番目に **`GP2`** という文字が見えます。裏返したまま **`GP2`の文字がある列**を見て、Micro-USB端子の角から数えて**1番目・2番目・3番目**に挿すのが一番確実です（表から見た場合は、USB端子を上にして左列の上から1・2・3番目になります）。
- **Omnibus側の見つけ方**：空きスロット（`DECK 1`）の2列のうち、**中央の`Pico②`に近い内側の列**の横に、USB端子側の端（上の写真では右端）から **`0` → `1` → `[-]`**（白抜きのマイナス印＝GND）と書かれています。`Pico①`の1番目を **`1`** に、2番目を **`0`** に、3番目を **`[-]`** に挿します。
- **それ以外のピン（特に反対側の外側列にある`VBUS`・`VSYS`・`+3V3`などの電源ピン）には絶対に挿さないでください**。むき出しの空きピンへの接触が心配な場合は、ピンヘッダ用の保護キャップ等を被せておくとより安全です。

<a id="wiring-step3"></a>
### 3. ケース等に収めてUSBケーブルを繋ぐ
![100均仕切り付きスタンドへの収納例](images/wiring-3-case.jpg)

1. **`Pico①`とOmnibusのピン同士が絶対に触れないようケース等に収めます。**
   - 100均の仕切り付きスタンドを使う場合、**下段にOmnibus一式、上段に`Pico①`** を入れれば仕切り壁でショートを防げます（中にクリップ・ネジ・小銭などの金属小物は絶対に入れないでください。ケーブルの硬さで`Pico①`が浮く場合は両面テープ等で軽く留めると安定します）。
   - ケース無しで置く場合も、基板同士やPCケース・モニターアーム等の金属部分に触れないようしっかり離して配置してください。
2. **USBケーブルを繋ぎます。**
   - **PC側**：`Pico②`（Omnibus中央） ── Micro-USBケーブル ── PCのUSB端子
   - **Switch2側**：`Switch2ドックのUSB-A端子` ── Micro-USBケーブル ── `Pico①`
   - ※USBアイソレータ（ADuM3160）を使う場合は、電源ノイズをPC側へ乗せにくくするため **`Switch2ドックのUSB-A端子` → `USBアイソレータ` → `Micro-USBケーブル` → `Pico①`** の順でドック側に直挿しします。

---

## 使い方

⚠️最初はまだイヤホン/ヘッドホンを耳に着けてはいけません！⚠️
Switch2本体の音量をMAXにして使う仕組みなので、音量設定が終わる前に耳に着けると、突然爆音が出て耳が死亡する可能性があります。
イヤホン/ヘッドホンはPico Audio Packの **`PHONES`と書いてある方の穴**（※隣の`LINE OUT`と書いてある穴ではありません！）に奥までしっかり挿して、まだ耳には装着せず机の上に置いておいてください。

<a id="usage-step1"></a>
### 1. Switch2側の設定
- Switch2をドックに入れ、音声出力先がUSBヘッドホン（表示名：`Biwamasu Mixer TX`）に切り替わっていることを確認します（音量ボタン押下時の表示や本体設定の「オーディオ」欄で確認できます）。
- Switch2の本体設定から「ヘッドホン バーチャルサラウンド」をON、「ヘッドホンの最大音量を下げる」をOFFにして、Switch2本体の音量を**MAX**（最大）まで上げておきます（小さいままだと後段で音量を上げたときにホワイトノイズが目立ちやすくなり、OBSに入る音量も小さくなるためです）。

<a id="usage-step2"></a>
### 2. WindowsとOBSの設定
- **PCの再生先**：Windowsの音声出力先を「**ヘッドホン (Biwamasu Mixer)**」にします。Windowsの音量スライダーはPC音（Discordや動画など）だけに効くため、通話音とのバランス調整もWindows側からそのまま行えます。（※「Switch2へのマイク送信」をオンにしている間だけもう一つ出る **`ライン (Mic to Switch2)`** はSwitch2ボイスチャットへのマイク音送信用なので、WindowsのPC音出力先には選ばないでください。）
- **OBSの設定**：OBSのソースから「音声入力キャプチャ」を追加し、デバイスに「**マイク (Biwamasu Mixer)**」または「**ライン (Biwamasu Mixer)**」（環境で表示名が異なります）を選びます。Windowsの「設定 → システム → サウンド → 入力」で該当デバイスを開き、**入力音量「100」・ミュート解除・「オーディオの強化」オフ**になっていることを確認してください。EQや音量調節を通らない無加工のSwitch2ゲーム音がそのままOBSに入ります。

<details>
<summary>(折りたたみ) OBSの音量スライダーと音ズレ調整（同期オフセット）の目安</summary>

- **OBS音量スライダーの目安**：ゲーム音のみを録画する場合は **`-3.0 dB 〜 0.0 dB`**、自分の声やDiscord通話も混ぜる場合は **`-15 dB 〜 -10 dB`** 付近が目安です。
- **OBS「同期オフセット」の目安**：本機の音声取り込み遅延は数msと小さいため、HDMIキャプチャボード側の映像遅延（数ms〜数十ms）の分だけ音の方が早く届く場合があります。音ズレが気になるときはテスト録画で確認し、OBSの「オーディオの詳細プロパティ」で該当デバイスの「**同期オフセット**」に**プラス値**（映像遅延分のms）を入れて合わせてください。

</details>

<a id="usage-step3"></a>
### 3. 音量とイコライザー（EQ）の設定
![Biwamasu Mixer Web設定ページ画面](images/setting-tool.png)

Chrome / Edge / VivaldiなどのChromium系ブラウザで[**Biwamasu Mixer Web設定ページ**](https://mugicha-xtx.github.io/biwamasu-mixer/)を開き、右上の **`[接続する]`** ボタンを押して **`Biwamasu Mixer`** を選ぶと繋がります（ソフトのインストールは不要です）。

- **マスター音量（全体の音量）**：僕の環境（Sony WH-1000XM6・電源ON・有線接続）では`-45 dB`くらいでちょうどいい音量になりました。初期値も`-45.0 dB`にしてあるので、イヤホンを机に置いたまま少しずつ動かして適した音量を探してみてください（ドラッグで連続移動、バーの空白クリックで`3 dB`刻み移動、ダブルクリックで初期値に戻ります）。
- **`0 dB`まで上げても音が小さい場合**：**いったんイヤホンを耳から外してマスター音量を下げてから**、Pico Audio Pack基板のゲインスイッチを`HI GAIN`に切り替えます。一気に音量が上がるので耳に着けたまま切り替えないでください（通電中に金属ドライバー等で触るとショートして危険なため、指の爪などで動かしてください）。
- **Switch2 / PCの個別音量とミュート**：それぞれの音量バランスを調整したり、右側の **`ミュート`** チェックで一時消音したりできます（ミュート状態は次回電源投入時に迷わないよう本体には保存されず自動解除されます。左右チェック用のテスト音は左メニュー **`[動作チェック]`** から鳴らせます）。
- **Switch2へのマイク送信**：PCマイクの声をSwitch2「ゲームチャット」へ送るときだけ「有効にする」にチェックを入れます（初期状態はオフ。繋ぎ方は下の[マイク併用欄](#mic-guide)を参照）。
- **イコライザー（EQ）の読み込み・編集・かける対象**：
  - **`[ファイルから読込...]`**（または画面へのドラッグ＆ドロップ）から、Equalizer APO / Peaceの設定ファイル（`C:\Program Files\EqualizerAPO\config`内の **`.peace` / `peace.txt`** ※Peaceの「エクスポート」はAudacity形式のため非対応）や、[autoeq.app](https://autoeq.app)で`EqualizerAPO ParametricEq`を選んで保存した`.txt`をそのまま読み込めます。
  - 左メニュー **`[イコライザー]`** から11バンドを個別編集でき、ブースト時は **`[自動調整]`** を押すと音割れしないよう自動でPreampを計算します。**`[AIで作る・貼付...]`** からAIに作ってもらった設定を貼ることもできます。
  - **`かける対象`** で **`[全体（Switch2 ＆ PC）]`** と **`[Switch2 のみ]`** を選べます。PC側の音にPC上のEqualizer APO等で別EQをかけている場合は **`[Switch2 のみ]`** にすると二重がけを防げます。
- **プロファイル（6枠）と本体保存**：上部または左メニュー **`[プロファイル管理]`** から最大6個の設定を即時切り替えられます。設定を記憶させるときは、**OBS等の録音を止めた状態で**右下の **`[本体に保存...]`**（または`Ctrl+S`）を押して保存枠（1〜6）と名前を決めて保存してください（保存の一瞬だけ約35〜40ms音声・録音が途切れるため）。本体のメモリに記憶されるので、**保存後はブラウザを閉じてしまって大丈夫です。**

<details>
<summary>(折りたたみ) Peaceを使っていない人向け：AIにイコライザー設定を作ってもらう方法・テンプレート</summary>

「このイヤホン/ヘッドホンをこういう音にしたいがイコライザーの作り方がわからない/作るのが面倒くさい」といった場合や、ゲーミングヘッドセットの専用ソフト（Logicool G HUB / Razer Synapse / SteelSeries Sonar等）やスマホアプリのEQを移植したい場合は、AIにイコライザー設定のインポート用データを作ってもらうことができます。AIがなんでもやってくれて便利な時代になったものですね。

1. **Web設定ページから頼む場合**
   - **`[AIで作る・貼付...]`** を押し、機種と希望を入力(任意)したあと、画面内の **`[AIへの依頼文をコピー]`** を押してChatGPT / Claude / Gemini等に貼り付けます。コピーした文章と一緒に他ソフトのEQ画面のスクショを添付してもOKです。
   - そのあとAIが出力したコードをコピーして下欄に貼り付け、**`[読み込んで反映]`** を押します。

2. **READMEから直接コピーして頼む場合のテンプレート**：

```text
Biwamasu Mixer（48kHz / 最大11バンド・パラメトリックEQ搭載ミキサー）に設定するための Equalizer APO 互換イコライザーデータを作成してください。

【私の環境・やりたいこと】
・使用しているイヤホン／ヘッドホン：（ここに機種名を書く、または普段使っているEQ画面のスクショや数値を貼る）
・音の好み・目的：（例：添付スクショのEQを再現したい ／ 低音のボワつきを抑えて声や足音を聞きやすくしたい 等）

【厳守してほしい出力フォーマット規則】
1. バンド数は最大 11 バンド以内とすること。（Filter 1 〜 Filter 11）10バンド以下の固定スライダー式EQを変換する場合はすべて `PK`（Q値は 1.41 前後）にすること。
2. 使用可能なフィルター種類は以下の3種類のみ：
   - `PK`（ピーキング：10 <= Fc <= 23500 Hz, -30.0 <= Gain <= +24.0 dB, 0.10 <= Q <= 20.00）
   - `LSC`（ローシェルフ：標準 Q 0.71）
   - `HSC`（ハイシェルフ：標準 Q 0.71）
3. デジタル音割れ（0 dBFS超過）を防ぐため、合成周波数特性の最大ピークが 0.0 dB 以下になるよう、最大ブースト量に応じたマイナスの `Preamp: -X.X dB`（-36.0 〜 0.0 dB）を必ず記載すること。
4. 1行目に `# Preset: （わかりやすい短い設定名）` を付け、以下のコードブロック形式で出力すること：

# Preset: カスタムEQ
Preamp: -3.5 dB
Filter 1: ON LSC Fc 100 Hz Gain 3.0 dB Q 0.71
Filter 2: ON PK Fc 250 Hz Gain -1.5 dB Q 1.41
...
```

</details>

<details>
<summary>(折りたたみ) コマンドライン（PowerShell）から操作する場合のコマンド例</summary>

展開したフォルダ（`README.md`と同じ階層）でPowerShellを開き、以下のコマンドを実行します。

```powershell
# 1. 現在の状態・双方向リンク・プロファイル一覧・TX/RXバージョン確認
.\scripts\Control-BiwamasuMixer.ps1 -ListProfiles

# 2. プロファイル枠（1〜6）の切り替え（-Slot）と、今の設定の指定枠への保存（-SaveToSlot）
.\scripts\Control-BiwamasuMixer.ps1 -Slot 2
.\scripts\Control-BiwamasuMixer.ps1 -MasterDb -42 -ProfileName "FPS足音用" -SaveToSlot 2

# 3. 全体音量（-MasterDb）の設定・本体保存
.\scripts\Control-BiwamasuMixer.ps1 -MasterDb -42 -Save

# 4. Peace 形式 EQ ファイルの読み込み・EQ対象選択（All または GameOnly）・本体保存
.\scripts\Control-BiwamasuMixer.ps1 -PeaceFile .\presets\sample-peace.txt -Eq On -EqTarget GameOnly -Save

# 5. Switch2音・PC音のバランス調整・保存
.\scripts\Control-BiwamasuMixer.ps1 -GameDb -3 -PcTrimDb 0 -Save

# 6. Switch2へのマイク送信の ON / OFF 切り替えと送信音量調整（RAMへ即時反映、-Save で録音停止中に本体保存）
.\scripts\Control-BiwamasuMixer.ps1 -MicSend On -MicSendDb 3 -Save
.\scripts\Control-BiwamasuMixer.ps1 -MicSend Off -Save

# 7. 左右チャンネル確認用テストトーン（左 440Hz / 右 660Hz）の再生・停止
.\scripts\Control-BiwamasuMixer.ps1 -TestTone On -TestToneSeconds 5
.\scripts\Control-BiwamasuMixer.ps1 -TestTone Off

# 8. 現在のプロファイルを初期値（EQ OFF / -45.0 dB）に戻して保存
.\scripts\Control-BiwamasuMixer.ps1 -ResetDefaults -Save

# 9. ファームウェア手動更新用（通常は Web 設定ツールを推奨。CLI から -Bootsel を使う場合は必ず 1 台ずつ！）
.\scripts\Control-BiwamasuMixer.ps1 -Bootsel
# Switch2 側 (Pico①) を PC へ接続して更新する場合:
# .\scripts\Control-BiwamasuMixer.ps1 -TargetTx -Bootsel
```

> **⚠️ CLI（`-Bootsel`）でファームウェアを更新するときの注意**
> - 通常は**Web設定ページ**からの更新を推奨します。CLIから`-Bootsel`を使う場合、`Pico Omnibus`（全ピン並列接続）上で2台同時にBOOTSELへ入れて書き込み先を取り違えるとピン出力衝突の危険があるため、**必ず1台ずつ**実行し、通常モードへの復帰を確認してから2台目へ進んでください（すでにPC上にBOOTSEL状態の`RP2350`が存在する場合、2台目の遷移は自動拒否されます）。
> - OBS等の録音中は録音欠落を防ぐため`-Save` / `-SaveToSlot` / `-FactoryResetAll`が拒否されます。録音停止後に実行してください。

※ダウンロードしたZIPから展開した直後にスクリプト実行ブロックが出た場合は、`Unblock-File`を実行するか`-ExecutionPolicy Bypass`付きで起動してください：

```powershell
Unblock-File .\scripts\Control-BiwamasuMixer.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\Control-BiwamasuMixer.ps1
```

</details>

<a id="fw-update"></a>
<details>
<summary>(折りたたみ) ファームウェアをアップデートするとき（ブラウザから更新・ボタン押し不要）</summary>

新しいファームウェアが出たときは、ケースを開けて基板のボタンを押さなくても[**Biwamasu Mixer Web設定ページ**](https://mugicha-xtx.github.io/biwamasu-mixer/)の左メニュー **`[ファームウェア更新]`** から更新できます（別機種・別側の`.uf2`を誤指定したときのブロック機能付きで、更新しても**本体に保存したプロファイル1〜6は消えずに残ります**）。

1. **PC側（`Pico②` / ミキサー本体）を更新するとき**
   - **`[最新バージョンに更新する]`**（最新時は **`[再書き込み]`**）→ **`[書き込みを開始する]`** を押します。
   - 初回のみブラウザ上部に接続許可ポップアップが出るので、**`RP2350 Boot`** を選んで **`[接続]`** を押します（画面右側に`[手順の続き: 「RP2350 Boot」を選んで書き込み開始]`ボタンが出た場合は、それを押して同様に選びます）。
   - ※途中でエクスプローラーの`RP2350`フォルダが自動で開きますが、何も入れずに放置してください。書き込みと照合が終わると自動で再起動してフォルダも閉じます。
2. **Switch2側（`Pico①`）を更新するとき**
   - 先に **`Pico①`のUSBケーブルだけをSwitch2ドックから抜いてPCのUSB端子へ繋ぎます**（ジャンパ線はそのままで大丈夫です）。
   - `Switch2側（Pico①）`欄から **`[書き込みを開始する]`** を押し、初回のみ順に出てくる **`Biwamasu Mixer TX`** と **`RP2350 Boot`** をそれぞれ選んで **`[接続]`** を押します。完了したらUSBケーブルをSwitch2ドックへ戻します。
3. **途中でやめたくなったとき・中断したとき**
   - **書き込み（Flash消去）開始前**であれば、画面の **`[書き込まずに通常モードへ戻す]`** ボタンでそのまま元の状態へ戻せます。
   - **Flash消去の開始後に通信断等で中断した場合**は元のファームウェアには戻せないため、USB接続を確認のうえ **`[手順の続き]`** ボタン、または開いている`RP2350`ドライブへの`.uf2`手動コピーで再書き込みして復旧してください。

</details>

---

<a id="mic-guide"></a>
## マイク（Discord通話・配信・Switch2「ゲームチャット」）を併用する場合の繋ぎ方

このミキサー自体にはアナログのマイク端子はありません（Windowsの録音に出る`マイク (Biwamasu Mixer)` / `ライン (Biwamasu Mixer)`はSwitch2のゲーム音取り込み専用です）。ボイチャや配信で使うマイクは**PC側**に繋ぎます。

- **USBマイク / PC直挿しの単体マイクを使う場合（基本）**：マイクはPCに繋ぎ、WindowsやDiscord・OBSの**入力**（マイク）に「**自分のマイク**」、**出力**（スピーカー）に「**`ヘッドホン (Biwamasu Mixer)`**」を選び、イヤホン・ヘッドホンはこのミキサーの`PHONES`穴に挿します。

<details>
<summary>(折りたたみ) 4極ゲーミングヘッドセットや、オーディオインターフェース（XLRマイク）・外部アンプを使う場合</summary>

- **マイク付きゲーミングヘッドセット／イヤホン（4極プラグ・1本線）の場合**：
  - `PHONES`穴に挿せば音は聴けますが、**ヘッドセット側のマイクは使えません**。通話には別途PCに繋ぐUSBマイクなどを用意するのが一番トラブルが少なくておすすめです。
- **XLRマイク＋オーディオインターフェースを使う場合（ダイレクトモニターを使わないとき）**：
  - オーディオインターフェースはPCへのマイク入力専用にして、ヘッドホンはこのミキサーの`PHONES`穴に繋ぎます。
- **手持ちのオーディオインターフェースや外部アンプにヘッドホンを繋ぎたい場合（ダイレクトモニター併用など）**：
  - Pico Audio Packの隣にある **`LINE OUT`穴**から、インターフェースのライン入力（`AUX IN` / `LINE IN`等）や外部アンプへケーブルで繋ぎ、ヘッドホンはその外部機器側に挿します。
  - **注意①（ループバックはOFF）**：インターフェース側の「ループバック（Loopback）」がオンだと、Switch2のゲーム音や通話相手の声までマイクに混ざって相手に返ってしまうため、必ずオフにしてください。
  - **注意②（ノイズが乗る場合）**：ミキサーとインターフェースの両方が同じPCにUSB接続された状態でアナログ接続するため、環境によっては「ブーン／ジー」というグランドループノイズが乗ることがあります。乗った場合は市販の**3.5mmグランドループアイソレータ**をケーブルの間に挟むと改善する場合があります。

</details>

<details>
<summary>(折りたたみ) PCに繋いだマイクの声をSwitch2本体の「ゲームチャット」にも送る方法</summary>

このミキサーには、PCに繋いだUSBマイクやXLRマイクの音を、**DiscordやOBSで使いながら同時にSwitch2本体へUSBマイク音声として送れる**機能が入っています。
Switch2で、ボイスチャット機能を使ったりマイクを使うゲームを遊んだりする際などに役立つかもしれません。

- **事前準備：Web設定ページで「Switch2へのマイク送信」をオンにする**
  - Switch2はUSBマイクが繋がっていると自動でそちらを優先する仕様のため、普段Switch2本体マイクを邪魔しないよう**初期状態はオフ**になっています。オフの間はWindowsの出力デバイス一覧からも自動で隠れます。
  - Web設定ページの **`Switch2へのマイク送信`** 欄で「**有効にする**」にチェックを入れると即時切り替わり、Windowsの出力先に **`ライン (Mic to Switch2)`** が現れるとともに、約1秒だけSwitch2側のUSB音声が再接続されます。
  - 電源オフ後もオンを維持したい場合は、録音停止中に右下の **`[本体に保存...]`** を押してください。保存後はプロファイルを切り替えても設定が維持されます。また、オンのままPCの電源を切っても約2秒で自動的にオフへ戻るため、PCオフ時はそのままSwitch2本体マイクで遊べます。
- **方法A：OBSを使っている場合（ノイズ抑制フィルタ等も効かせられるのでおすすめ）**
  1. OBSの「設定 → 音声 → 詳細 → **モニタリングデバイス**」で **`ライン (Mic to Switch2)`** を選んで「OK」を押します。
  2. OBSの「音声ミキサー」にある自分のマイクの歯車アイコン →「**オーディオの詳細プロパティ**」を開き、自分のマイクの「**音声モニタリング**」を **`モニターと出力`**（録画・配信に自分の声を入れたくないときは`モニターのみ（出力はミュート）`）にします。（※ゲーム音やデスクトップ音声は必ず **`モニターオフ`** のままにしてください。オンにするとゲーム音までボイチャ相手に送られます）
- **方法B：OBSを起動せずに送りたい場合（Windows標準機能）**
  1. Windowsキー＋`R`で`mmsys.cpl`を開き、「**録音**」タブから自分のマイクをダブルクリックします。
  2. 「**聴く**」タブで「**このデバイスを聴く**」にチェックを入れ、「このデバイスを使用して再生する」から **`ライン (Mic to Switch2)`** を選んで「OK」を押します。
- **音量調整とSwitch2側のマイク切り替え**：送信音量や一時ミュートはWeb設定ページから操作できます。オンの状態でも、Switch2の「設定 → オーディオ」やゲームチャット設定からUSBマイク（`Biwamasu Mixer TX`）と本体マイクを手動で切り替えられます。

</details>

---

## よくありそうな質問（FAQ）
- **Q. キャプチャボードを使っている環境で「ジー／ブーン」というノイズが乗ります**
  - A. キャプボ経由とミキサー経由の2か所でSwitch2とPCが繋がり、グランドループノイズが発生している可能性が高いです。**ADuM3160搭載USBアイソレータ**（12Mbps Full-Speed対応品）を **`Switch2ドックのUSB-A端子 → USBアイソレータ → Micro-USBケーブル → Pico①`** の位置に挟むと直る場合があります。
- **Q. 片耳からしか音が出ない／音がすごく遠い**
  - A. 新品のPico Audio Packのイヤホン穴は少し硬めです。プラグの根元まで「カチッ」と奥まで挿さっているか、また`LINE OUT`ではなく **`PHONES`** の穴に挿しているか確認してください。
- **Q. 音は出るがホワイトノイズ（サーッという音）が気になる**
  - A. `PHONES`穴は基板上の小型アンプを通るため、Web設定ページ側で音量を大きく絞って使う都合上、静かな部屋や感度の高いイヤホン・ノイキャン機ではアンプ自体の残留ノイズが聞こえる場合があります。上から順に試してみてください。
    1. **まず設定を確認する（無料）**：Audio Pack基板のスイッチを **`LO GAIN`** 側にし、Switch2本体の音量は **MAX** にして、音量調節はWeb設定ページのマスター音量で行ってください（Switch2側が小さいままだとノイズが目立ちます）。
    2. **外部アンプやオーディオインターフェースを持っている場合（無料）**：`PHONES`穴ではなく、隣の **`LINE OUT`穴**（小型アンプを通らない出力）から外部機器のライン入力へ繋ぎ、ヘッドホンはその外部機器側に挿すとホワイトノイズを避けられます。
    3. **ミキサー単体で抑えたい場合（定番・約1,000円）**：市販の**音量調節付き3.5mm延長コード**（オーディオテクニカ`AT3A50ST`など）や**アッテネーター**をイヤホンとの間に挟みます。Web設定ページのマスター音量を少し大きめ（`-20 dB`前後）に上げ、手元のアナログボリュームで絞るとホワイトノイズごと下げられます（※安すぎるボリュームコードは絞りすぎると左右差が出ることがあります）。
    - ※補足（一般推奨ではありません）：作者環境では`Sony WH-1000XM6`（電源ON・有線接続）を`LINE OUT`穴に直挿ししてノイズを減らせた例がありますが、本来は外部アンプ等へ繋ぐ端子のため、機種によっては音質の変化や音量不足・歪みが起きます。基本は上の1〜3の方法を使ってください。
- **Q. Switch2側の音が小さい**
  - A. biwamasu-mixerはSwitch2の音量を最大にして使う前提で設計しているため、Switch2本体の音量を少しでも下げていると音が小さく聞こえると思います。Switch2側の設定→オーディオ設定の「ヘッドホンの最大音量を下げる」を無効にし、Switch2本体の音量を最大にしてください。
- **Q. Switch2の音だけ鳴らない（Web設定ページで`Switch2: 待機中`のまま）**
  - A. ①Switch2の出力先が`Biwamasu Mixer TX`になっているか、②ジャンパ線3本が **`Pico①`の`GP2`列・USB側から1・2・3番目 ⇔ Omnibus `DECK 1`内側列（`Pico②`寄り）の`1`・`0`・`[-]`**（1番と2番はクロス）に挿さっているか、③充電専用のMicro-USBケーブルを使っていないか、の3点を確認してください。
- **Q. Switch2側をSwitch2以外（初代Switch・PS5・スマホ・別のPCなど）に繋いでも使えますか？**
  - A. `Pico①`は標準的なUSBオーディオ機器（UAC1 / 48kHz）として動くので使える可能性は高いです。初代Switchとスマホでは動きました。しかし僕の手元にはSwitch2とWindows 11しかなく、それ以外の機器は検証できないためサポート対象外です。試す場合は自己責任でお願いします。
- <a id="faq-webhid"></a>**Q. WebHIDって何ですか？**
  - A. WebHIDは、PC版のChromeやEdgeやVivaldiなどのChromium系ブラウザに搭載されている、**ブラウザからUSB機器と直接やり取りすることができる**機能です。  
    最近のゲーミングデバイス（例:Wooting、ASUS ROGなど）の設定ツールなどで徐々に導入され始めている仕組みです。  
    この方式のメリットとして、PCに専用`.exe`ソフトやドライバをインストールしたり、裏で常駐させたりする必要がないことが挙げられます。

    設定はミキサー本体のフラッシュメモリに保存できるため、保存が終わったらブラウザを閉じても大丈夫です。

    また、Biwamasu MixerのWebHID設定ページは外部には全くデータを送らない仕組みになっており、設定内容を他人が覗き見ることはできません。

    注意点として、**スマホ版ブラウザはWebHID非対応なほか、PCでもFirefoxやSafariなどの非Chromium系ブラウザはWebHID非対応です。**  
    **WebHID設定ツールを使うには、PCのChromium系ブラウザが必要になります。**

---

<a id="license"></a>
## ライセンス・著作権表示（License & Third-Party Notices）

- 本プロジェクトの独自ソースコード・Web設定ページ・ハードウェア設計図・配線写真・スクリプト・プリセット・ドキュメントは**MIT License**（`Copyright (c) 2026 mugicha_xtx`）で公開されています（[LICENSE](LICENSE)）。
- ビルドに使用しているサードパーティ製ライブラリ（Raspberry Pi Pico SDK・TinyUSB・ARM CMSIS・pico_printf・newlib等）の著作権およびライセンス条件は[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)および[licenses/](licenses/)を参照してください（配布用ZIPにも自動同梱されます）。

---

<a id="english-summary"></a>
## English Summary (For Open-Source Hardware & USB PID Reviewers)

**Biwamasu Mixer** (formerly `Switch2 Pico Audio Pack Bridge`) is a dual-RP2350 open-source USB audio bridge and hardware mixer released under the **MIT License** (`Copyright (c) 2026 mugicha_xtx`).

### Architecture & Hardware
- **Hardware Platform**: Two wired **Raspberry Pi Pico 2 H** boards (`RP2350`, `PICO_BOARD=pico2`, no `cyw43` wireless stack), a **Pimoroni Pico Omnibus** (Dual Expander), and a **Pimoroni Pico Audio Pack** (`PCM5100A` I2S DAC + `PAM8908` headphone amp), assembled without soldering or a custom PCB. The schematic, BOM, and netlist are in **[hardware/README.md](hardware/README.md)** ([hardware/schematic.svg](hardware/schematic.svg)).
- **Inter-MCU UART Link**: 3-wire, 3 Mbps full-duplex UART DMA link with isolated 5V USB power rails (`U1` `GP0` -> `U2` `GP1` for `S2AUD002` 48 kHz 16-bit stereo console audio; `U2` `GP0` -> `U1` `GP1` for `S2MIC001` 48 kHz 16-bit mono voice-chat mic audio + 500 ms heartbeat; common `GND`). `U2` keeps `GP0` in High-Z input mode until valid `S2AUD002` frames lock on `GP1` to prevent miswiring contention.

### Two Separate USB Functions (Why Two USB PIDs Are Requested)
1. **`firmware/tx-bridge` (`biwamasu-mixer-tx.uf2`, `BRIDGE_USB_PID`) — Console USB Host Port**
   - Enumerates as **`Biwamasu Mixer TX`**: UAC 1.0 USB Headset (48 kHz stereo speaker OUT + optional 48 kHz mono mic IN) + Vendor HID (`S2B5`) with software BOOTSEL support.
   - Forwards console stereo PCM over UART and returns downmixed, pace-adapted PC microphone audio to console GameChat when enabled.
2. **`firmware/rx-mixer` (`biwamasu-mixer-rx.uf2`, `MIXER_USB_PID`) — PC USB Host Port**
   - Enumerates as **`Biwamasu Mixer`**: Dual-UAC 2.0 composite audio device (`Headphone` OUT + `Line` IN + `Mic to Switch2` Line OUT with UAC2 connector presence detection) + Vendor HID (`UAP2`).
   - **Core 1 SRAM DSP**: Runs I2S DMA, the 4-point Catmull-Rom PC resampler (paired with a Core 0 PIO I2S clock servo on the Switch 2 path), and a float32 Cytomic TPT SVF 11-band parametric EQ (Core 0 float64-computed coefficients, RBJ-equivalent transfer function; `Switch 2 + PC Mix` or `Switch 2 Only`) in SRAM on Core 1 (`~4.6–4.9 ms` estimated console-to-headphone latency). Keeps I2S clocks continuous across normal edits, RAM profile switches, and Flash saves, and mutes `GP22` across BOOTSEL reboots.
   - **OBS Raw Capture (`Line` IN)**: Branches upstream of the mixer/EQ (`0.0 dB` max Feature Unit; bit-exact when OS input volume is 100, unmuted, and audio enhancements are off).
   - **Host Control**: Single-file WebHID/WebUSB interface ([`web/index.html`](web/index.html), `Content-Security-Policy: default-src 'none'`) and PowerShell CLI (`scripts/Control-BiwamasuMixer.ps1`) for mixing, Peace EQ import, 6-slot onboard profile storage, and `PICOBOOT` firmware updates.

### Build & Dependencies
- Toolchain setup, unit tests, and reproducible packaging (`dist/release/biwamasu-mixer-release.zip`, containing no `.exe` binaries) run via `scripts/Setup-Toolchain.ps1` and `scripts/Build-Release.ps1`. Third-party notices are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- `include/usb_ids.h` defaults to `0x0000` placeholders with a compile-time `#error` guard until official open-source USB PIDs are assigned.
