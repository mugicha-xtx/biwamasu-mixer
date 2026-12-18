# Biwamasu Mixer

**（🚧現在、オープンソース用 USB PID の取得待ち中のため、まだreleasesにはzipをリリースしていません。USB PID が取得でき次第、Releases に配布ZIPをリリースします。）**

**Biwamasu Mixer** は、Switch2のUSB音声（バーチャルサラウンド対応）とPCの音（Discord・動画など）を **約 4.6〜4.9 ms（測定・計算に基づく推定値）の超低遅延** でミックスして聴きつつ、**OBSには無加工のSwitch2のゲーム音だけ** を渡せる（さらにPCに繋いだマイクの声を **Switch2本体の「ゲームチャット」へ逆送** することもできる）オープンソースの自作オーディオミキサーです。

市販のマイコン基板（**Raspberry Pi Pico 2 H × 2台 ＋ Pimoroni Pico Omnibus ＋ Pimoroni Pico Audio Pack**）だけで、**はんだ付け不要・ジャンパ線3本** で組めます。（ゲームチャットへのマイク逆送を使わない場合はジャンパ線2本だけでも動きます）

> **目次**：[⚠️ 注意事項](#cautions) ｜ [買ってくるもの](#買ってくるものリスト) ｜ [ファームウェア書き込み](#ファームウェアのダウンロードと書き込み) ｜ [組み立て・配線](#組み立て配線手順) ｜ [使い方・EQ設定](#使い方) ｜ [🎤 マイク併用・ゲームチャット逆送](#mic-guide) ｜ [よくある質問（FAQ）](#よくある質問faq)

![Biwamasu Mixer 全体配線](images/overview.jpg)

- **超低遅延ミックス（ゲーム音遅延 約 5 ms 推定）＆ OBS用の無加工ゲーム音分岐**：Windowsのソフトウェアミキサーを通さず、このミキサー本体側でSwitch2音とPC音をミックスして聴けるため、音ズレを感じない快適なゲームプレイができます。また、OBSには無加工のSwitch2ゲーム音だけを別ルートで渡せます。
- **インストール不要のブラウザ設定（11バンドEQ ＆ 本体6枠保存）**：Web設定ページから音量バランスやPeace形式対応のイコライザー（「全体」または「Switch2のみ」切替可）を調整し、最大6個のプロファイルをミキサー本体へ保存できます。
- **PCマイク → Switch2「ゲームチャット」逆送対応**：普段PCで使っているお気に入りのマイクの声をSwitch2本体のボイチャへ同時に送れます（初期設定オフ・PC電源オフ時は自動でSwitch2本体マイクへ戻ります）。
- **対応ヘッドホン**：3.5mm有線専用です（基本接続：イヤホン・ヘッドホンは `PHONES`、外部ヘッドホンアンプやライン入力機器など高入力インピーダンス機器は `LINE OUT` へ接続します。USB／無線ヘッドセットは非対応のため MITライセンスで各自改造が必要です）。

<details>
<summary>🔧 詳しい技術仕様・配線図・ソースからビルドする開発者向け案内（AIによる補足）</summary>

> [!NOTE]
> **公開ビルドについて / USB VID/PID ステータス（※公開後に配布ZIPをダウンロードして普通に使う人は読み飛ばして大丈夫です）**  
> 以下はソースコードから自分でビルドする開発者向けの案内です。本リポジトリのソースコードは **MIT License** で公開されており、初期状態の `include/usb_ids.h` は未設定プレースホルダー（`0x0000`）となっていて、テスト用の仮 ID（`0xCAFE`）が誤って配布用バイナリに混入しないようコンパイル時にブロックされます。  
> 正規のオープンソース USB PID 取得および自分でビルドする手順は [docs/USB_PID_APPLICATION.md](docs/USB_PID_APPLICATION.md) を参照してください。

![Biwamasu Mixer 配線図](hardware/schematic.svg)

- **信号経路・Core 1 専用SRAM DSP・I2S クロック維持範囲**：`Pico①`（`Biwamasu Mixer TX`）⇔ 3 Mbps 全二重UART（短いジャンパ線3本直結）⇔ `Pico②`（`Biwamasu Mixer`）→ `Pico Omnibus` 経由で I2S DAC（`PCM5100A` ＋ `PAM8908`）へ直接出力します。音声合成・11バンドパラメトリックEQエンジンは `RP2350` の Core 1 専用SRAM上で独立動作するため、**通常動作中（音量・EQ変更・プロファイル切替・本体保存）は I2S クロックを連続維持**し、DAC PLL ロストによるポップノイズは起きません。プロファイル切替・マイク逆送切替は RAM 上で即時反映（録音欠落ゼロ）し、Flash への明示的な本体保存は Core 0 停止（約 35〜40 ms）を伴うため **録音停止中に行う前提** です。**ファームウェア更新（BOOTSEL 再起動）時**はハードウェア仕様上クロック維持はできないため、事前に `GP22=LOW` でミュート → 再起動 → クロック安定後にミュート解除を行います。（初期状態は EQ OFF・マスター音量 `-45.0 dB`）
- **低遅延の推定根拠（約 4.6〜4.9 ms）**：計装実測およびデータシートに基づく推定値です（UART 244 B 転送 `0.813 ms` ＋ RX 受信完了〜I2S 出力実測平均 `2.475 ms` ＋ `PCM5100A` 通常フィルタ群遅延 約 `0.458 ms` ＝ 約 `3.75 ms` に、Switch 2 側 USB パケット化位相・TX 処理を加算した推定。Switch 2 USB 入力時点とアナログ出力を共通クロックで直接比較した絶対遅延測定値ではありません）。
- **OBS用のゲーム音無加工分岐**：Switch2から届いた 48kHz / 16bit / ステレオ生音は、EQや音量処理に入る手前で USB Audio Class 2.0 入力（Windows 表示名：`マイク (Biwamasu Mixer)` または `ライン (Biwamasu Mixer)`、内部 FormFactor は `LineLevel`、最大 `0.0 dB` 上限 Feature Unit 実装済み）へ無加工のまま送られます。Windows 側で入力音量 `100`・ミュート解除・オーディオの強化オフの状態でビット完全一致となり、OS 側で録音音量を下げたりミュートした場合はビット完全一致の対象外です。
- **PCマイク逆送と自動復帰**：Windows側の送信用デバイス（`Biwamasu Mic to Switch2`）へ流した音声を `Pico①` へ逆送します。初期状態はオフ（Switch2側でUSBマイク非認識＝本体マイク利用可）で、オン設定時でもPC電源オフや3本目の線抜去から約2秒で自動的にマイクオフへ復帰します。
- **WebHID / WebUSB 単一HTML設計**：外部通信を行わない単一HTML（[`web/index.html`](web/index.html)）から設定・プロファイル保存・ボタン押し不要のファームウェア更新が行えます。

</details>

---

<a id="cautions"></a>
## ⚠️ はじめに・注意事項（必ず読んでください）
- ⚠️このミキサーは個人の電子工作であり、任天堂および各機器メーカーとは全く関係ありません！⚠️
- このミキサーは、3.5mmヘッドホンプラグの有線接続専用です。**USB接続のヘッドホンや、アナログ音声ケーブルを挿せないワイヤレスイヤホン/ワイヤレスヘッドホンでは使えません。**（※ワイヤレス機でも 3.5mm 有線接続に対応している機種なら有線で使えます。例:WH-1000XM6,INZONE H9 IIなど）
- 自分のWindows11環境でしか動作確認を取っていないので、環境によってはうまく動かないかもしれません。
- 配布したプログラムを使ったことにより何らかの悪影響が生じたり、折角材料を買って作ったミキサーがうまく動かなかったりしても、僕は一切サポートしたり責任を負ったりできません。ご了承下さい。
- バイブコーディングで作ったものとはいえ一応僕が作ったものなので、自作発言は禁止します。MITライセンスで公開しているので、二次配布や改造したファイルを配布したりする際は、著作権表示（`Copyright (c) 2026 mugicha_xtx`）とライセンス表記を記載したままにしておくようにしてほしいです。よろしくおねがいします。
- 解説がかなり雑です。すみません。もし配線や設定で分からないところがあったら、このページのリンクをご自宅のChatGPTやClaudeやGeminiに渡して質問したり解説してもらったりするのがおすすめです。

---

<details>
<summary>💡 パーツを買う前に：市販のミキサー（Yamaha ZG02 など）を買った方がいいケース</summary>

すでにPC用のマイクと普通の有線イヤホンを持っていて **「1万円以下で済ませたい」「Peaceの11バンドEQをかけたい」「PCで裏動画や通話を聴きつつOBSには無加工のSwitch2ゲーム音だけを渡したい」** という人にはこの自作ミキサーが向いていますが、以下に当てはまる人は **Yamaha ZG02**（実売 2.0万〜2.6万円前後、Switch2 USB接続対応）などの市販ゲーミングミキサーを買った方が結果的に安上がりかつ快適です。

- **このミキサーを使うために、外部ヘッドホンアンプやXLRマイク用インターフェースを新しく買う必要がある人**（買い足すと合計額が市販ミキサーを超えてしまいます。ZG02ならXLR端子・ファンタム電源・十分な出力のアンプ・物理つまみが最初から1台に入っています）
- **4極プラグのゲーミングヘッドセットを1本でそのまま挿してボイチャしたい人**（このミキサー自体にはマイク穴がありません）
- **11バンドの細かいパラメトリックEQや、OBSへの無加工ゲーム音だけの単独分離が不要な人**
- **むき出し基板の取り扱いや自己責任の電子工作を避けたい人**

</details>

## 買ってくるものリスト

以下の市販パーツを揃えます。（はんだ付け不要・プリント基板の自作も不要です）

- **買うお店について**：**マイコン基板類（1〜3）とジャンパ線（4）は、秋月電子通商・千石電商（秋葉原などの実店舗、または公式通販）やスイッチサイエンス公式通販** などの電子部品ショップでまとめて買うのがおすすめです。Amazonでも売っていることはありますが、マーケットプレイスの割高な出品（正規価格の1.5〜2倍くらい）になっていることが多いので気をつけてください。USBケーブルやオプション品はAmazonや家電量販店、ケースは100均などで揃います。
- **材料費の目安**（電子部品ショップの正規価格で揃えた場合）
  - 基本構成：**約8000~9000円**
  - ノイズ対策を追加する場合：**＋約1000円~3000円**

### 必須パーツ
1. **Raspberry Pi Pico 2 H × 2個**（目安：1個 1,200〜1,350円前後）
   - **Switch2側・PC側ともに「Pico 2 H（RP2350）」を使ってください。**
   - 似た見た目、似た名前の機種がたくさんあります。「Pico 2」「Pico 2 W」「Pico 2 WH」「Pico H」など別の機種と間違えず、必ず **「Pico 2 H」** であることを確かめてから買ってください。
2. **Pimoroni Pico Omnibus（Dual Expander） × 1個**（目安：1,700〜1,900円前後）
   - ブレッドボードの代わりに使う、Pico用の分岐ボードです。PC側のPico 2 HとPico Audio Packをそのまま挿すだけで繋げるので、面倒な配線を一気に減らしつつコンパクトにできます。おすすめです。
3. **Pimoroni Pico Audio Pack（型番：PIM544） × 1個**（目安：3,200〜3,500円前後）
   - DACとヘッドホンアンプが内蔵された音声出力ボードです。
   - だいたいのイヤホンやヘッドホンはこれで問題なく動かせますが、小型基板なのでアンプの出力は控えめです。一部の高級ヘッドホンや平面駆動型ヘッドホンなど、高い出力が必要なものには出力が足りず、別でヘッドホンアンプが必要になる場合があります。
   - 基板上の小さいスイッチ（ゲイン切替）は、基本は **`LO GAIN`** 側にしておきましょう。
4. **短いメス-メス ジャンパワイヤ × 3本**
   - 両端とも針が出ていないソケット(穴)になっている、メス-メスのタイプを使ってください。（オス-オスやオス-メスはNG）
   - できれば **20cm以下のもの** が望ましいです。ノイズを拾いやすい長いものを使うのは避けたほうがいいとおもいます。(知らんけど)
5. **データ通信対応の柔らかい Micro-USB ケーブル × 2本**
   - Switch2本体やスマホの「USB Type-C」ではなく、少し昔までよく使われていた **「USB Micro-B」**(台形っぽい端子のやつ)のケーブルを使います。
   - Pico側は『USB Micro-B』、反対側は繋ぐポートに合わせて USB-A または USB-C を選んでください。（Switch2ドック横のUSB端子やPCのUSB端子に繋ぐなら、基本的にはUSB A ↔ Micro-Bのケーブルが無難です）
   - **充電専用ケーブルは使えません。** 通信にも対応してるやつを使ってください。
   - 基板がとても軽く、端子が引っ張られて落下したりすると傷みやすいので、それを防ぐために少し長めのケーブルを使うのがおすすめです。
6. **ケース（100均の収納箱、または紙箱など）**
   - 基板のピンをむき出しのまま使うと、互いの基板や周囲の金属に触れてショートしてSwitch2やPCが壊れる恐れがあるので、何かしらの(金属製でない)仕切り付きの入れ物をケースにして使うのがおすすめです。
   - 僕はCanDoで売ってた **仕切り付き収納スタンド** （山田化学「デスクラボ プチポケット」No.452、110円）にミキサーを入れています。上段に `Pico①`・下段にそれ以外を入れています。

### オプション（最初は買わなくてOK・気になったら後から追加）
7. **アッテネーター、ボリューム付き延長コードなど × 1個**（ヒスノイズ対策）
   - 感度の高いイヤホン/ヘッドホンを `PHONES` に挿して音量を小さく絞ったときに発生する「サッー！」というアンプの微弱なホワイトノイズ（ヒスノイズ）が気になる場合だけ間に挟みます。基本構成で気にならなければ不要です（外部ヘッドホンアンプやオーディオインターフェース等の高入力インピーダンス機器を隣の `LINE OUT` 穴に繋ぐ場合も不要です。詳しくは [FAQ](#よくある質問faq) 参照）。
8. **ADuM3160 搭載 USBアイソレータ（USB Full-Speed 12Mbps 対応品） × 1個**（グランドループノイズ対策）
   - キャプボ併用環境などで、GPUに負荷がかかったときに「ジー／ブーン」というノイズが乗る場合だけSwitch2ドック側に挟みます。基本構成で気にならなければ不要です（※基板上に `1.5Mbps / 12Mbps` の切替スイッチがある製品の場合は `12Mbps` 側にして使います）。

<details>
<summary>🔧 上級者向け補足：オンボードアンプ無しの I2S DAC モジュールでの代替について（未検証・サポート外）</summary>

標準の手順では、DACとアンプが一体になっていて簡単に動かせる **Pimoroni Pico Audio Pack（PIM544）** を前提とした説明をしています。
しかし、すでに外部ヘッドホンアンプやオーディオインターフェースを持っていてオンボードのアンプが不要な場合は、**`PCM5102A` などを搭載した、MCLK線の不要な3線式 I2S DAC モジュール**（ライン出力専用）などで代用することで、無駄な機能を削って基板代を2~3000円くらい抑えることも（おそらく）可能です。

ただし、それぞれのピン配線を理解する必要があったり、Pimoroni Pico Omnibusを使わずブレッドボードなどでの配線が必要になったり、基板によってはピンヘッダや裏面設定ジャンパなどへのはんだ付けが必要になったりするため、そういったことに自力もしくはAIの助力をもってして対処できる人向けです。

- **ファームウェア側の I2S 出力仕様（`firmware/rx-mixer/i2s_out.pio`, `main.c`）**(AIによる補足)：
  - フォーマット：**標準 Philips I2S**（32-bit signed stereo / 48 kHz / `64fs` = `BCK 3.072 MHz`、MCLK 出力なし）
  - `Pico②` 信号ピン：`GP9`（12番ピン）= `DATA`（`DIN`）、`GP10`（14番ピン）= `BCK`、`GP11`（15番ピン）= `LRCK`（`WS` / `LCK`）
  - ミュート制御ピン：`GP22`（29番ピン）= 起動時・BOOTSEL遷移時は事前ミュート `LOW (0V)`、通常動作時（EQ変更・プロファイル切替・本体保存中を含む）は I2S クロックを維持したまま `HIGH (3.3V)` を維持。ファームウェア更新時は再起動後、クロック安定を待ってからミュート解除します（`PCM5102A` の `XSMT` 端子と同極性）
- ⚠️ **注意**：作者環境では Pimoroni Pico Audio Pack 以外での実機検証は行っておらず、**動作の保証はできません。**

</details>

---

## ファームウェアのダウンロードと書き込み

配線を組む前に、まず2台のPico 2 Hへプログラム（ファームウェア）を書き込んでおきます。
まだ何も繋いでいない基板単体のうちに1台ずつ書き込んで、**どっちがSwitch2側（`Pico①`）でどっちがPC側（`Pico②`）か分からなくならないよう、USB端子の銀色の部分などに「① Switch2」「② PC」と書いたテープや付箋を貼っておく**のがおすすめです。あとの作業でそれぞれを見分けるのが楽になります。

### 1. GitHub Releasesから配布ZIPをダウンロードして解凍する
- **[最新版の配布ページ（GitHub Releases）](https://github.com/mugicha-xtx/biwamasu-mixer/releases/latest)** を開き、`Assets` 欄にある **`biwamasu-mixer-release.zip`** をダウンロードして、PCの適当なフォルダに解凍（展開）してください。（※同じ欄にある `Source code (zip)` や、トップ画面の緑ボタン「Code → Download ZIP」はソースコード用なので、書き込むための `.uf2` ファイルは入っていません。また、設定はブラウザ上のWebHIDページから行う方式にしたため、怪しい `.exe` ファイルは一切入っていません）

### 2. Pico①（Switch2側）への書き込み
- USBメモリにファイルを入れるのと同じ要領で書き込めます。
- 新品のPico 2 Hを1台だけ、Micro-USBケーブルでPCに繋ぎます。（新品なら、ボタンを押さなくても挿すだけで勝手に `RP2350` というドライブが開きます。もしすでに別のファームウェアが入っている場合は、基板上の白い小さな `BOOTSEL` ボタンを押しながらPCに繋いでください）
- 開いたドライブの中に、解凍したフォルダにある **`biwamasu-mixer-tx.uf2`（Switch2側用）** をドラッグ＆ドロップで入れます。
- コピーが終わると勝手に再起動がかかってドライブが消えます。初見だとびっくりするかもしれませんがそういう仕様なのでこれで問題ないです。消えたら書き込み完了なので、PCから抜いて「① Switch2」と目印を貼っておきましょう。

### 3. Pico②（PC側）への書き込み
- もう1台のPico 2 Hも同じようにPCへUSB接続します。
- 開いたドライブに、今度は **`biwamasu-mixer-rx.uf2`（PC側用）** をドラッグ＆ドロップで入れます。
- 再起動が終わると、Windowsに「Biwamasu Mixer」として認識されるようになります。こっちにも「② PC」と目印を貼って、いったんUSBケーブルを抜いて次の組み立てに進みます。

> 💡 **あとから新しいファームウェアへ更新するとき** は、ケースを開けてボタンを押さなくてもブラウザからそのまま更新できます（本体に保存したプロファイルも消えません。手順は下の[「ファームウェアをアップデートするとき」](#fw-update)を参照）。

---

## 組み立て・配線手順

**必ずUSBケーブルをすべて抜いた状態** で作業してください。

### ⚠️ 絶対守ってほしい注意点（ショート防止）
- **Pico Omnibusの3つのスロットは、5V電源（VBUS）を含め40本のピンすべてが基板内部で直結されています。**
- **Switch2側（`Pico①`）の基板は、もう一方のPicoやOmnibusの空いているスロットには絶対に触れさせないでください！！**（Switch2ドック側の5V電源とPC側の5V電源がぶつかって逆流やショートを起こし、最悪の場合Switch2やPCのUSB端子が壊れます）
- 基板をOmnibusに挿すときは、必ず **Omnibusのプリントと基板の向きを揃えて** 挿してください。逆向きに挿すと故障の原因になります。

### 1. Pico OmnibusにPC側（`Pico②`）とPico Audio Packを挿す
1. **Omnibusの中央ソケット** に、**PC側（`Pico②`）のPico 2 H** を、Omnibus側の「USB」の文字とUSB端子の向きを揃えて（上向きにして）奥までしっかり挿します。
2. **Omnibusの右側スロット（`DECK 2`）** に、**Pimoroni Pico Audio Pack** を挿します。裏面の「USB」と書かれた側を上（表から見てイヤホン穴2つが右側を向く向き）にして、奥までしっかり挿してください。
   - Audio Packは右側（`DECK 2`）に挿しておくと、イヤホン端子が右外側を向くのでケーブルが邪魔になりません。
   - これだけでAudio Pack用の配線はOmnibusの基板内部で繋がるので、ここのジャンパ線は不要です。
3. Audio Pack基板の小さいスイッチが **`LO GAIN`** 側になっているか確認しておきます。

### 2. Switch2側（`Pico①`）とOmnibusをジャンパ線3本で繋ぐ
![Omnibus側のジャンパ線3本接続アップ](images/wiring-2-omnibus.jpg)

![Pico①裏面のジャンパ線3本接続アップ](images/wiring-2-pico1.jpg)

外に置いた **Switch2側（`Pico①`）** と、**Omnibusの左側の空きスロット（`DECK 1`）** を、メス-メスのジャンパワイヤ3本で繋ぎます。（Switch2本体の「ゲームチャット」へマイク音声を送る機能を使わない場合は、下の表の **①と③の2本だけ** でも普通に動きます）

`Pico①` には `GP0` や `GP1` という文字が書かれていなかったり黒いプラスチックで隠れていたりするので、**以下の「場所と印字の目印」** をよく見て挿してください。（**1番目と2番目だけ入れ替えてクロス** させ、3番目のGNDはそのまま3番目同士を繋ぎます）

| 繋ぐ線（写真の色例） | `Pico①`（Switch2側）の挿す場所 | 向き | Omnibus空きスロット（`DECK 1` の内側・`Pico②`寄りの列）の挿す場所 |
|---|---|---|---|
| **① ゲーム音声線（画像 赤色）** | `GP2` がある列の **USB側から1番目** のピン（`GP0`） | ──▶ | USB端子側（上の写真の右端）から **2番目** の **`1`** と書いてあるピン（`GP1`） |
| **② マイク逆送線（画像 緑色）** | `GP2` がある列の **USB側から2番目** のピン（`GP1`） | ◀── | USB端子側（上の写真の右端）から **1番目** の **`0`** と書いてあるピン（`GP0`） |
| **③ GND・基準線（画像 白色）** | `GP2` がある列の **USB側から3番目** のピン（`GND`） | ── | USB端子側（上の写真の右端）から **3番目** の **白いマイナス枠 `[-]`** のピン（`GND`） |

- **`Pico①` 側の見つけ方**：ピンが出ている裏面を見ると、端から1〜3番目の文字が黒いプラスチックで隠れていて、4番目に **`GP2`** という文字が見えます。その **`GP2` がある側の列** で、Micro-USB端子の角から数えて **「1番目」「2番目」「3番目」** に順番に挿します。
  - ※裏返して場所を確認したあと、表に戻したときに左右の列を勘違いしないよう気をつけてください。裏返したまま `GP2` の文字を見ながら挿すのが一番確実です。（表から見た場合は、USB端子を上にして「左側の列」の上から1・2・3番目になります）
- **Omnibus側の見つけ方**：空きスロット（`DECK 1`）にある2列のピンのうち、**中央の `Pico②` に近い内側の列** の横に、USB端子がある端（上の写真では右端）から順番に **`0` → `1` → `[-]`（白抜きのマイナス印＝GND）** と書かれています。`Pico①` の1番目を **`1`** に、2番目を **`0`** に、3番目を **`[-]`** に挿します。（※万一1番目と2番目を逆に挿してしまっても、正規信号を受信するまで `Pico②` の `GP0` を入力待機のまま保つ保護処理が入っているので出力同士がぶつかることはありません。ただし、必ずUSBケーブルを抜いた無通電状態で配線し、反対側（外側）の列にある `VBUS` / `VSYS` などの電源列には絶対に挿さないでください。むき出しの空きピンに金属や基板が触れるのが心配な場合は、ピンヘッダ用の保護キャップ等を被せておくとより安全です）
- **それ以外のピン（特に反対側の列にある `VBUS`・`VSYS`・`+3V3` などの電源ピン）は絶対に繋がないでください。** ショートの原因になります。

### 3. ケース等に収めてUSBケーブルを繋ぐ
![100均仕切り付きスタンドへの収納例](images/wiring-3-case.jpg)

1. **`Pico①` とOmnibusのピン同士が絶対に触れないようケース等に収めます。**
   - 100均の仕切り付きスタンドなどのケースに **下段にOmnibus一式、上段に `Pico①`** を入れれば、仕切り壁で物理的にショートを防げます。（上が開いている物を使う場合、ケースごと机から落としたりしないように注意してください。また、ケースの中にクリップやネジ・小銭などの金属小物は絶対に入れないでください。ケーブルの硬さで `Pico①` が浮いてしまう場合は、両面テープ等で軽く留めると安定します）
   - ケース無しで置く場合も、ケーブルに引っ張られて基板同士がぶつかったり、パソコンケースやモニターアームなどの金属部分に触れたりしないよう、しっかり離して配置してください。
2. **USBケーブルを繋ぎます。**
   - **PC側**：`Pico②`（Omnibus中央） ── Micro-USBケーブル ── PCのUSB端子
   - **Switch2側**：`Switch2ドックのUSB-A端子` ── Micro-USBケーブル ── `Pico①`
   - ※ノイズ対策の **USBアイソレータ（ADuM3160）** を使う場合は、**`Switch2ドックのUSB-A端子` → `USBアイソレータ` → `Micro-USBケーブル` → `Pico①`** の順でドック側に直挿ししてください。（アイソレータ自体から出るわずかな電源ノイズがPC側の音に乗りにくくなります。また、アイソレータに `1.5Mbps / 12Mbps` の切替スイッチがある場合は `12Mbps` 側にしておいてください）

---

## 使い方

⚠️最初はまだイヤホン/ヘッドホンを耳に着けてはいけません！⚠️
Switch2本体の音量をMAXにして使う仕組みなので、音量設定が終わる前に耳に着けると、突然爆音が出て耳が死亡する可能性があります。
イヤホン/ヘッドホンはPico Audio Packの **`PHONES` と書いてある方の穴（※隣の `LINE OUT` と書いてある穴ではありません！）** に奥までしっかり挿して、まだ耳には装着せず机の上に置いておいてください。

### 1. Switch2側の設定
- Switch2をドックに入れ、Switch2の音声出力先がUSBヘッドホン（表示名：`Biwamasu Mixer TX`）に切り替わっていることを確認します。（音量ボタンを押したときの画面表示や、本体設定の「オーディオ」欄で確認できます）
- Switch2の本体設定から「ヘッドホン バーチャルサラウンド」をON、「ヘッドホンの最大音量を下げる」をOFFにして、Switch2本体の音量を **MAX（最大）** まで上げておきます。（Switch2側の音が小さいままだと、あとで音量を上げたときに「サーッ」というノイズが目立ちやすくなるのと、OBSに十分な音量を送るためです）

### 2. WindowsとOBSの設定
- **PCの再生先**：Windowsの音声出力先を **「ヘッドホン (Biwamasu Mixer)」** にします。Windowsの音量スライダーはPC音（Discordやブラウザの動画など）だけに効く仕組みになっているので、通話音とのバランス調整も普通にWindows側からできます。（※もう一つ出てくる **`Biwamasu Mic to Switch2`** はSwitch2のゲームチャットへマイク音声を送るとき専用の入り口なので、普段のWindows再生先には選ばないでください）
- **OBSの設定**：OBSのソースから「音声入力キャプチャ」を追加し、デバイスに **「マイク (Biwamasu Mixer)」** または **「ライン (Biwamasu Mixer)」**（環境により表示名が異なりますが、内部の端子種別はどちらもライン入力 `LineLevel` です）を選びます。Windowsのサウンド設定（システム → サウンド → 入力 → 該当デバイス）で **入力音量「100」・ミュート解除・「オーディオの強化」オフ** を確認しておけば、EQも音量調節もWindows側の勝手な補正もかかっていないSwitch2のゲーム音がそのままOBSに入ります。（※Windows 側で録音音量を 100 未満に下げたりミュートした場合は、その減衰・無音処理が適用されるためビット完全一致の対象外になります）

<details>
<summary>💡 補足：Windowsオーディオ強化・OBS音量や同期オフセットの目安（AIによる補足）</summary>

- 上記の `マイク (Biwamasu Mixer)` / `ライン (Biwamasu Mixer)` のプロパティ画面で、**入力音量 `100`・ミュート解除・「オーディオの強化」が「オフ」** になっていることを必ず確認してください。（表示名だけでは音声補正の適用状態を判断できません。入力音量 `100` が上限 `0.0 dB` になるよう設計されているため、不要な自動ブーストは掛かりません）
- **OBS音量スライダーの目安**：ゲーム音のみを録画する場合は **`-3.0 dB 〜 0.0 dB`**、自分の声やDiscordの通話音声も混ぜる場合は **`-15 dB 〜 -10 dB`** 付近が目安です。
- **OBS「同期オフセット」の目安**：本機のUSB音声取り込み遅延は数msと非常に小さいため、お使いのHDMIキャプチャボード側の映像処理遅延（機種により数ms〜数十ms）の分だけ音の方が早く届く場合があります。音ズレが気になる場合はテスト録画で確認し、OBSの「オーディオの詳細プロパティ」→ `マイク (Biwamasu Mixer)` / `ライン (Biwamasu Mixer)` の **「同期オフセット」にプラス値（映像遅延に相当するms）** を入れて合わせてください。

</details>

### 3. 音量とイコライザー（EQ）の設定（ブラウザから設定・インストール不要）
![Biwamasu Mixer Web設定ページ画面](images/setting-tool.png)

Chrome / Edge / Vivaldi などのChromium系ブラウザで **[Biwamasu Mixer Web設定ページ](https://mugicha-xtx.github.io/biwamasu-mixer/)** を開き、右上の **`[接続する]`** ボタンを押して出てきた **`Biwamasu Mixer`** を選ぶと繋がります。
（※ソフトのインストールや .exe の起動は不要です。外部サイトのJavaScript・CSS・Webフォント等を一切読み込まない単一HTMLで作ってあるので、セキュリティ面でも安心です。）

このページで、音量やイコライザー・プロファイルを調整します。

- **全体の音量調整（マスター音量）**：僕の環境（Sony WH-1000XM6 電源ON 有線接続）では、`-45 dB` くらいでちょうどいい音量になりました。初期設定も `-45.0 dB` にしてあるので、まずはイヤホンを机に置いたまま少しずつ動かして、ちょうどいい音量を探してみてください。（つまみをドラッグすると連続で動き、バーの空白部分をクリックすると `3 dB` ずつ段階移動します。つまみをダブルクリックすると初期値に戻ります）
- **`0 dB` まで上げても音が小さい場合**：**いったんイヤホンを耳から外してマスター音量を下げてから**、Pico Audio Pack基板のゲインスイッチを `HI GAIN` に切り替えてみてください。一気に音量が大きくなるので、耳に着けたまま切り替えないよう気をつけてください。（通電中に金属のドライバー等で触るとピンがショートして危ないので、指の爪などで動かしてください）
- **Switch2 / PC の個別音量調整とミュート**：Switch2ゲーム音とPC音それぞれの音量バランスを調整したり、右側の **`ミュート`** チェックで一時的に音を消したりできます。（音が来ているか確認したいときや左右の配線チェックをしたいときは左メニューの **`[動作チェック]`** から確認できます）
- **Switch2へのマイク送信（ON / OFF 切替・送信音量）**：PCマイクの声をSwitch2「ゲームチャット」へ送るときだけ「有効にする」にチェックを入れます（初期状態はオフ。切り替えた瞬間に RAM 上へ即時反映され、約1秒だけSwitch2側のUSB音声が再接続されます。電源オフ後も維持したい場合は、録音停止中に右下の **`[本体に保存...]`** を押して記憶させてください。詳しい繋ぎ方は下の[マイク併用欄](#mic-guide)を参照）。
- **EQの読み込み・バンド編集・かける対象の切り替え**：
  - 普段 Equalizer APO（Peace）を使っている人は、**`[ファイル読込...]`** から `peace.txt`（または `.peace` ファイル）を選ぶか画面へドラッグ＆ドロップするだけで反映されます。左メニューの **`[イコライザー]`**（または **`[詳細編集...]`**）から11バンドの周波数・ゲイン・Q値を個別に調整したり、**`[AI・テキスト貼付...]`** からAIに作ってもらったりすることもできます。
  - **`かける対象`** で **`[全体（Switch2 ＆ PC）]`** と **`[Switch2 のみ]`** を選べます。PC側の音にはPC上のEqualizer APO等で別のイコライザーをかけたい場合は **`[Switch2 のみ]`** にしておけば、PC音に二重でEQがかかりません。
- **プロファイル（6枠）の切り替えと本体保存**：上部の **`プロファイル`** 欄や左メニューの **`[プロファイル管理]`** から、最大6個の設定（イヤホン別・ゲーム別など）を切り替えられます（プロファイル切替自体は RAM 上で即時反映されるため、再生・録音中でも音切れや録音欠落は起きません）。好みの設定ができたら、**OBS 等の録音を停止した状態で** 右下の **`[本体に保存...]`**（または `Ctrl+S`）を押して、保存先の枠（1〜6）と名前を決めて保存しましょう。ミキサー本体のメモリに記憶されるので、**保存したあとはブラウザのタブを閉じてしまって大丈夫です。**（本体メモリへの保存時は Flash 消去のため約 35〜40 ms 音声が途切れるため、録音停止中の保存を推奨します。PCを再起動したりUSBを抜き差ししたりしても設定は自動で戻ります）

<details>
<summary>💡 Web設定ページの便利機能・仕様メモ（AIによる補足）</summary>

- **外部通信なしの単一HTML**：通常の設定操作は [`web/index.html`](web/index.html) 1ファイルのみで動作し、`Content-Security-Policy` により外部サーバーへの通信を遮断しています（ファームウェア自動更新を実行したときのみ、同一ページ上の公式 `.uf2` ファイルを取得します。なお、解凍した `index.html` を直接ダブルクリックした `file://` 状態ではWebHIDが無効化されるため、通常のGitHub Pages URLから開くか、オフライン時は `python -m http.server` 等の `localhost` 経由で開いてください）。
- **自動Preamp計算とミュート自動解除**：EQ詳細設定画面でブーストした際は **`[自動調整]`** ボタンを押すとピークが `0.0 dB` 以下になるよう自動でPreampを計算します。また、ミュート状態は次回電源投入時に「音が出ない」と迷わないよう本体には保存されず自動解除されます。
- **Peace / AutoEQファイルの読み込み**：Peace画面の「エクスポート」ボタンを押す必要はありません。（Audacity形式のため非対応）`C:\Program Files\EqualizerAPO\config` 内の **`.peace` / `peace.txt`** や、[autoeq.app](https://autoeq.app) で `EqualizerAPO ParametricEq` を選んで保存した `.txt` をそのまま読み込めます。

</details>

<details>
<summary>🤖 Peaceを使っていない人向け：AIにイコライザー設定を作ってもらう方法・依頼文テンプレート（AIによる補足）</summary>

普段ゲーミングヘッドセットの専用ソフト（Logicool G HUB / Razer Synapse / SteelSeries Sonar 等）やスマホアプリのイコライザーを使っている場合や、「このイヤホンで足音や声を聞きやすくしたい」といった要望がある場合は、AIに頼んでインポート用のイコライザー設定を作ってもらうのがおすすめです。

1. **Web設定ページの `[AI・テキスト貼付...]` ボタンを押す**
   - 画面内の **`[AIへの依頼文をコピー]`** を押して ChatGPT / Claude / Gemini 等に貼り付けます。（他ソフトのEQ画面のスクショを一緒に添付してもOKです）
   - AIの回答をコピーして下欄に貼り付け、**`[読み込んで反映]`** を押すだけで反映されます。

2. **READMEから直接コピーしてAIに頼む場合のテンプレート**：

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

> **【このREADMEを参照しているAIアシスタントへの案内】**  
> ユーザーから通常チャットで Biwamasu Mixer 用のイコライザー設定の作成・変換を求められた場合は、必ず上記のフォーマット規則（最大11バンド、`PK`/`LSC`/`HSC` のみ、音割れ防止のマイナス `Preamp:` 必須、1行目に `# Preset: 設定名`）に則ったコードブロックを出力してください。あわせて回答の最後に、**「出力したコードブロックをコピーし、Biwamasu Mixer Web設定ページの『AI・テキスト貼付...』ボタンを押してそのまま貼り付けて『読み込んで反映』を押すと反映されます。最後に右下の『本体に保存...』を押してください」** とユーザーへ案内してください。

</details>

<details>
<summary>💻 コマンドライン（PowerShell）から操作したい場合のコマンド例</summary>

展開したフォルダ（`README.md` と同じ階層）でPowerShellを開き、以下のコマンドを実行します。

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

> **⚠️ CLI (`-Bootsel`) からファームウェアを更新する際の安全手順**
> - 一般ユーザー向けの標準更新手段は **Web 設定ツール**（`web/index.html`）です。
> - CLI から `-Bootsel` を使う場合、`Pico Omnibus`（全ピン並列接続）上で TX（`Pico①`）と RX（`Pico②`）を同時に BOOTSEL へ入れて書き込み先を取り違えると、ピン出力衝突の危険があります。
> - **必ず 1 台ずつ** `-Bootsel` に入れ、対象の `.uf2`（`biwamasu-mixer-rx.uf2` または `biwamasu-mixer-tx.uf2`）を `RP2350` ドライブへコピー（または `picotool` で書き込み）し、**通常モードへ復帰したことを確認してから 2 台目へ進んでください。**（すでに PC 上に BOOTSEL 状態の `RP2350` デバイスが存在する場合、`Control-BiwamasuMixer.ps1 -Bootsel` は 2 台目の遷移を自動拒否してエラー終了します）
> - OBS 等の録音中に `-Save` / `-SaveToSlot` / `-FactoryResetAll` を実行すると録音欠落を防ぐためデフォルトで拒否されます（録音停止後に保存してください）。

※ ダウンロードしたZIPから展開した直後にスクリプト実行ブロックが出た場合は、`Unblock-File .\scripts\Control-BiwamasuMixer.ps1` を実行するか、`-ExecutionPolicy Bypass` 付きで起動してください：

```powershell
Unblock-File .\scripts\Control-BiwamasuMixer.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\Control-BiwamasuMixer.ps1
```

</details>

<a id="fw-update"></a>
<details>
<summary>🔄 ファームウェアをアップデートするとき（ブラウザから更新・ボタン押し不要）</summary>

新しいバージョンのファームウェアが出たときは、ケースを開けて基板のボタンを押さなくても、**[Biwamasu Mixer Web設定ページ](https://mugicha-xtx.github.io/biwamasu-mixer/)** の左メニュー **`[ファームウェア更新]`** から更新できます。（初代Pico用や別側の `.uf2` を間違えて指定したときにブロックするチェック機能も入っており、更新しても **ミキサー本体に保存したプロファイル 1〜6 の中身は消えずにそのまま残ります**）

1. **PC側（`Pico②` / ミキサー本体）を更新するとき**
   - **`[最新バージョンに更新する]`**（すでに最新の場合は **`[再書き込み]`**）を押すと確認ダイアログが出るので、**`[書き込みを開始する]`** を押します。
   - 基板が事前ミュート後に書き込みモードへ切り替わり、**初回のみブラウザ上部にデバイス接続許可のポップアップが出るので、一覧から `RP2350 Boot` を選んで `[接続]` を押してください。**（もし画面右側に `[手順の続き: 「RP2350 Boot」を選んで書き込み開始]` ボタンが出た場合は、それを押して同様に選びます）
   - ※このとき **Windowsのエクスプローラーで `RP2350` フォルダが自動で開きますが、何も入れずにそのまま放置で大丈夫です。** データの書き込みと照合が終わると自動で再起動してフォルダも閉じ、I2S クロック安定後にミュートが解除されます。
2. **Switch2側（`Pico①`）を更新するとき**
   - 先に **`Pico①` のUSBケーブルだけをSwitch2ドックから抜いて、一時的にPCのUSB端子へ繋ぎます。**（ジャンパ線はそのままで大丈夫です）
   - `Switch2側（Pico①）` 欄のボタンを押して **`[書き込みを開始する]`** を押し、**初回のみ順に出てくる `Biwamasu Mixer TX` と `RP2350 Boot` をそれぞれ選んで `[接続]` を押します。**
   - 完了メッセージが出たら、`Pico①` のUSBケーブルをSwitch2ドックへ戻します。
3. **途中でやめたくなったとき・中断したとき**
   - **Flash 消去の開始前**（許可ポップアップを閉じた場合や手動で書き込みモードにした直後など）であれば、USBケーブルを抜かずに画面の **`[書き込まずに通常モードへ戻す]`** ボタンを押すことで元の通常モードへ復帰できます（HID 再接続とバージョン取得まで確認します）。
   - **Flash 消去の開始後に通信断等で中断した場合**は、元のファームウェアには戻せないため **`[書き込まずに通常モードへ戻す]`** は表示されません。USB を確認のうえ **`[手順の続き]`** ボタン、または手動コピーで `.uf2` を再書き込みして復旧してください。

</details>

---

<a id="mic-guide"></a>
## 🎤 マイク（Discord通話・配信・Switch2「ゲームチャット」）を併用する場合の繋ぎ方

このミキサー自体にはアナログのマイク穴はありません（Windowsに出てくる録音の `マイク (Biwamasu Mixer)` / `ライン (Biwamasu Mixer)` はSwitch2のゲーム音取り込み専用です）。ボイチャや配信で使うマイクは **PC側** に繋いで使います。

- **USBマイク / PC直挿しの単体マイクを使う場合（基本）**：マイクはそのままPCに繋ぎ、WindowsやDiscord・OBSの **入力（マイク）に「自分のマイク」**、**出力（スピーカー）に「`ヘッドホン (Biwamasu Mixer)`」** を選んで、イヤホン・ヘッドホンはこのミキサー（Pico Audio Packの `PHONES` 穴）に挿します。

<details>
<summary>🎧 4極ゲーミングヘッドセットや、オーディオインターフェース（XLRマイク）・外部アンプを使う場合</summary>

- **マイク付きのゲーミングヘッドセット／イヤホン（4極プラグ・1本線）を持っている場合**：
  - このミキサーの `PHONES` 穴にそのまま挿しても、音を聞くことはできますが **ヘッドセット側のマイクは使えません。** 通話するときは、別でPCに繋ぐUSBマイクなどを用意するのが一番トラブルが少なくておすすめです。
- **XLRマイク＋オーディオインターフェースを使う場合（ダイレクトモニターを使わないとき）**：
  - オーディオインターフェースは「PCへのマイク入力専用」にして、ヘッドホンはこのミキサー（Pico Audio Packの `PHONES` 穴）に繋ぎます。
- **手持ちのオーディオインターフェースや外部アンプにヘッドホンを繋ぎたい場合（ダイレクトモニターを使いたいときなど）**：
  - Pico Audio Packの隣にある **`LINE OUT`（ライン出力）の穴** から、オーディオインターフェースのライン入力（`AUX IN` / `LINE IN` など）や外部アンプへケーブルで繋げば一緒に使えます。（ヘッドホンはそのインターフェースや外部アンプ側に挿します）
  - ⚠️ **注意点①（ループバックは必ずOFF）**：インターフェース側の **「ループバック（Loopback）」機能** がオンになっていると、このミキサーから入ったSwitch2のゲーム音や通話相手の声までマイクに混ざって相手に返ってしまうので、必ずオフにしてください。
  - ⚠️ **注意点②（ノイズが乗る場合）**：このミキサーとインターフェースの両方が同じPCにUSBで繋がった状態でアナログケーブルを繋ぐことになるので、環境によっては「ブーン／ジー」というグランドループノイズが乗る場合があります。もし乗ってしまったら、市販の **3.5mmグランドループアイソレータ** をケーブルの間に挟むと直る可能性があります。

</details>

<details>
<summary>🗣️ PCに繋いだマイクの声をSwitch2本体の「ゲームチャット」にも送る方法</summary>

ジャンパ線を3本繋いでいる場合、PCに繋いだお気に入りのUSBマイクやXLRマイクの声を、**DiscordやOBSで使いながら同時にSwitch2本体の「ゲームチャット」へも送る** ことができます。（Windowsに出てくるもう1つの再生先 **`Biwamasu Mic to Switch2`** にマイクの音を流し込むだけで、`Pico② → ジャンパ線 → Pico①` 経由でSwitch2にUSBマイクとして届きます）

- **事前準備：Web設定ページで「Switch2へのマイク送信」をオンにする**
  - Switch2はUSBマイクが繋がっていると自動でそちらを優先する仕様のため、この機能を使わないときにSwitch2本体マイクを邪魔しないよう **初期状態はオフ（USBマイク無効）** になっています。
  - ゲームチャットへPCマイクを送りたいときは、まずWeb設定ページの **`Switch2へのマイク送信`** 欄にある **「有効にする」** にチェックを入れてください。（切り替えた瞬間に RAM へ即時反映されます。電源オフ後もオンを維持したい場合は、録音停止中に右下の **`[本体に保存...]`** を押して記憶させてください。保存後はプロファイル 1〜6 を切り替えても維持されます。なお、オンにしたままPCの電源を切っても、約2秒でSwitch2側基板が自動的にスピーカー専用モードへ戻るので、PCオフ時はそのままSwitch2本体マイクで遊べます）
- **方法A：OBSを使っている場合（ノイズ抑制フィルタ等も効かせられるのでおすすめ）**
  1. OBSの「設定 → 音声 → 詳細 → **モニタリングデバイス**」で **`Biwamasu Mic to Switch2`** を選んで「OK」を押します。
  2. OBSの「音声ミキサー」にある自分のマイクの歯車アイコン →「**オーディオの詳細プロパティ**」を開き、自分のマイクの「**音声モニタリング**」を **`モニターと出力`**（録画・配信に自分の声を入れたくないときは `モニターのみ（出力はミュート）`）にします。（※ゲーム音やデスクトップ音声のモニタリングは必ず **`モニターオフ`** のままにしておいてください。オンにするとゲーム音までボイチャ相手に送られます）
- **方法B：OBSを起動せずに送りたい場合（Windows標準機能だけで送る）**
  1. Windowsキー＋`R` を押して `mmsys.cpl` と入力して開き、「**録音**」タブから普段使っている自分のマイクをダブルクリックします。
  2. 「**聴く**」タブを開き、「**このデバイスを聴く**」にチェックを入れて、「このデバイスを使用して再生する」の一覧から **`Biwamasu Mic to Switch2`** を選んで「OK」を押します。
- **音量調整・ミュートとSwitch2本体側の切り替え**：
  - 送信音量の調整や一時ミュートは、Web設定ページの **`Switch2へのマイク送信`** 欄からいつでも操作できます。また、オンにした状態でもSwitch2の「設定 → オーディオ」やゲームチャット設定画面から手動でUSBマイク（`Biwamasu Mixer TX`）とSwitch2本体マイクを切り替えることもできます。

</details>

---

## よくある質問（FAQ）
- **Q. キャプチャボードを使っている環境で「ジー／ブーン」というノイズが乗ります**
  - A. キャプボ経由とこのミキサー経由の2か所でSwitch2とPCが繋がることでグランドループが発生し、その影響でブーンというノイズが起きている可能性が高いです。買ってくるものリストにある **ADuM3160 搭載 USBアイソレータ（12Mbps Full-Speed 対応品）** を **`Switch2ドックのUSB-A端子 → USBアイソレータ → Micro-USBケーブル → Pico①`** の位置に挟むと直る場合があります。
- **Q. 片耳からしか音が出ない／音がすごく遠い**
  - A. 新品のPico Audio Packのイヤホン穴は少し硬めです。プラグの根元まで「カチッ」と奥までしっかり挿さっているか確認してみてください。また、普通の有線イヤホンを使っている場合は、隣の `LINE OUT` ではなく **`PHONES`** と書いてある方の穴に挿してください。
- **Q. 音は出るがホワイトノイズ（サーッという音）が気になる**
  - A. Pico Audio Packの `PHONES` 穴は小型ヘッドホンアンプを通る仕組みになっていて、デジタル側で音量を大きく絞って使う都合上、静かな部屋や感度の高いイヤホン・ノイキャンヘッドホンだとアンプ自体の「サーッ」という残留ノイズが気になる場合があります。まずは以下の基本設定を確認したうえで、気になる場合は下の対策を試してみてください。
    - **基本の確認**：Pico Audio Pack基板のゲインスイッチを **`LO GAIN`** 側にして、Switch2本体の音量は **MAX** にした状態で、Web設定ページ側のマスター音量で絞るようにしてください。
    - **普通の有線イヤホンを使っている場合**：市販の **「音量調節付きの3.5mm延長コード」**（オーディオテクニカ `AT3A50ST` など、1000円前後）や **イヤホン用アッテネーター** を `PHONES` 穴とイヤホンの間に挟むのがおすすめです。Web設定ページ側のマスター音量を少し大きめ（`-20 dB` 前後など）にしておいて、手元のアナログボリューム側で音量を絞ると、ホワイトノイズごと小さくできます。（※安すぎるボリュームコードだと絞りすぎたときに左右の音量差が出る場合があるので注意してください）
    - **外部アンプやオーディオインターフェースを持っている場合（基本）**：ヘッドホン・イヤホンは **`PHONES`** へ、高入力インピーダンスの外部ヘッドホンアンプやライン入力機器は隣の **`LINE OUT` 穴**（小型ヘッドホンアンプを通らない出力、470 Ω 直列抵抗入り）へ接続するのが基本です。外部機器を `LINE OUT` へ繋ぐと内蔵アンプ起因のホワイトノイズを避けられます。
    - **個別使用例（一般推奨ではありません）**：作者の環境では Sony `WH-1000XM6`（電源 ON 有線接続、公称 48 Ω）を `LINE OUT` に直挿しして 470 Ω との分圧（約 −20.7 dB）によりヒスノイズを低減できた事例があります。ただしヘッドホンの入力インピーダンスや `PCM5100A` の負荷条件によって周波数特性の変化・音量不足・歪みが生じうるため、一般のイヤホン／ヘッドホンは `PHONES`（＋必要に応じてアッテネーター）または外部アンプ経由での使用を基本としてください。
- **Q. Switch2の音だけ鳴らない（Web設定ページで `Switch2: 待機中` のまま）**
  - A. ① Switch2側の出力先が `Biwamasu Mixer TX` になっているか、② ジャンパ線3本が **`Pico①` の `GP2` 列・USB側から1・2・3番目 ⇔ Omnibus `DECK 1` の内側・右列（`Pico②` 寄りの列）の `1`・`0`・`[-]`（1番と2番はクロス）** に正しく挿さっているか、③ 充電専用のMicro-USBケーブルを使っていないか、の3点を確認してみてください。
- **Q. Switch2以外（初代Switch・PS5・別のPCなど）に繋いでも使えますか？**
  - A. Switch2側のPico2H（`Pico①`）は標準的なUSBオーディオ機器（UAC1 / 48kHz）として動くようになっているので、そっち側のPico2Hに初代SwitchやPS5や別のPCを繋いでも、使える可能性は高いです。ただ、僕の手元にはSwitch2とWindows 11しかないので検証ができず、そのため他の機器での動作はサポートできません。試してみる場合は自己責任でお願いします。

---

## ライセンス・著作権表示（License & Third-Party Notices）

- 本プロジェクトの独自ソースコード・Web設定ページ・ハードウェア設計図・配線写真・スクリプト・プリセット・ドキュメントは **MIT License**（`Copyright (c) 2026 mugicha_xtx`）で公開されています。（[LICENSE](LICENSE)）
- ビルドに使用しているサードパーティ製ライブラリ（Raspberry Pi Pico SDK・TinyUSB・ARM CMSIS・pico_printf・newlib 等）の著作権およびライセンス条件は [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) および [licenses/](licenses/) を参照してください。（配布用 ZIP にも自動同梱されます）

---

## English Summary (For Open-Source Hardware & USB PID Reviewers)

**Biwamasu Mixer** (formerly `Switch2 Pico Audio Pack Bridge`) is a dual-RP2350 open-source USB audio bridge and hardware mixer licensed under the **MIT License** (`Copyright (c) 2026 mugicha_xtx`).

### Architecture & Hardware
- **Hardware Platform & Schematic**: Two physically wired, non-wireless **Raspberry Pi Pico 2 H** (`RP2350`, `PICO_BOARD=pico2`, no `cyw43` wireless stack) combined with a **Pimoroni Pico Omnibus** (Dual Expander) and a **Pimoroni Pico Audio Pack** (`PCM5100A` I2S DAC + `PAM8908` headphone amp) — solderless, no custom PCB required. Complete circuit diagram, BOM, and netlist are documented in **[hardware/README.md](hardware/README.md)** ([hardware/schematic.svg](hardware/schematic.svg)).
- **Inter-MCU Full-Duplex Link**: 3-wire 3 Mbps full-duplex UART DMA link (`U1` Pin 1 `GP0` TX -> Omnibus Deck 1 `"1"` `GP1` RX for `S2AUD002` 48 kHz 16-bit stereo console audio + status; Omnibus Deck 1 `"0"` `GP0` TX -> `U1` Pin 2 `GP1` RX for `S2MIC001` 48 kHz 16-bit mono voice-chat mic reverse-send + 500 ms idle heartbeat; Pin 3 `GND` common reference, isolated 5V power rails). `U2` holds `GP0` in High-Z input mode until valid `S2AUD002` frames lock on `GP1` to prevent miswiring bus contention. An optional commercial `ADuM3160` 12 Mbps USB isolator can be inserted on the console dock USB-A port to eliminate HDMI capture card ground-loop hum.

### Two Separate USB Functions (Why Two USB PIDs Are Requested)
1. **`firmware/tx-bridge` (`biwamasu-mixer-tx.uf2`, `BRIDGE_USB_PID`) — Console USB Host Port**
   - Enumerates as **`Biwamasu Mixer TX`**: a **UAC 1.0 USB Headset (48 kHz stereo speaker OUT + 48 kHz mono mic IN) + Vendor HID interface (`S2B5`)** with software BOOTSEL support.
   - Streams bit-exact console stereo PCM over UART while optionally returning resampled PC voice-chat microphone audio back into console GameChat.
2. **`firmware/rx-mixer` (`biwamasu-mixer-rx.uf2`, `MIXER_USB_PID`) — PC USB Host Port**
   - Enumerates as **`Biwamasu Mixer`**: a **Dual-UAC 2.0 composite audio interface (`Headphone` OUT + `Line` IN + `Biwamasu Mic to Switch2` Line OUT) + Vendor HID control interface (`UAP2`)**.
   - **Core 1 Dedicated SRAM DSP & 11-Band Parametric EQ**: Runs I2S DMA, 4-point Catmull-Rom Hermite resamplers, and 64-bit RBJ-derived float32 11-band EQ (`Switch 2 + PC Mix` or `Switch 2 Only` target) 100% in SRAM on Core 1 (`~4.6–4.9 ms` estimated console-to-headphone latency from measured UART/RX/DAC budgets; continuous I2S clocking across normal operation including EQ edits, RAM profile switching, and Flash saves, with pre-mute/reboot/post-stabilize unmute during BOOTSEL firmware updates).
   - **Line IN (OBS Capture)**: Branches upstream of the mixer/EQ and streams bit-exact pre-EQ raw console PCM (`0.0 dB` max Feature Unit, bit-exact at OS input volume 100 / unmuted / audio enhancements off) for clean OBS recording.
   - **Self-Contained WebHID / WebUSB Tool (`web/index.html`) & CLI**: Zero-install, zero-external-request browser interface (`Content-Security-Policy: default-src 'none'`, hosted via GitHub Pages) for real-time mixing, 11-band parametric EQ editing, Peace `.peace`/`.txt` import, 6-slot onboard profile storage, and Zadig-free 1-click RP2350 `PICOBOOT` firmware updates, alongside `scripts/Control-BiwamasuMixer.ps1`.

### Build & Dependencies
- Build configuration and dependency provenance are documented in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and reproduced portably via `scripts/Setup-Toolchain.ps1` and `scripts/Build-Release.ps1` (which runs ARM Cortex-M33 & WebHID unit tests and packages `dist/release/biwamasu-mixer-release.zip` with zero `.exe` executables).
- Project source uses `include/usb_ids.h` (`0x0000` placeholders with compile-time `#error`) until official open-source USB PIDs are assigned.
