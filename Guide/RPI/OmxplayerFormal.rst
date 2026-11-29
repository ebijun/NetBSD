.. 
 Copyright (c) 2026 Jun Ebihara All rights reserved.
 Redistribution and use in source and binary forms, with or without
 modification, are permitted provided that the following conditions
 are met:
 1. Redistributions of source code must retain the above copyright
    notice, this list of conditions and the following disclaimer.
 2. Redistributions in binary form must reproduce the above copyright
    notice, this list of conditions and the following disclaimer in the
    documentation and/or other materials provided with the distribution.
 THIS SOFTWARE IS PROVIDED BY THE AUTHOR ``AS IS'' AND ANY EXPRESS OR
 IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES
 OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED.
 IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY DIRECT, INDIRECT,
 INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT
 NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
 DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
 THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
 (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF
 THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

============================================================
NetBSD上のomxplayer不定クラッシュを形式手法で調べる
============================================================

Raspberry Pi 向けの動画プレイヤー omxplayer を NetBSD (pkgsrc) で使っていると、
**ときどき不定に落ちる** という問題がありました。
本資料では、この問題の原因を探すために

* アプリケーション (omxplayer)
* ライブラリ (raspberrypi-userland の VCHIQ ライブラリ)
* カーネル (NetBSD の vchiq ドライバ)

の 3 層を **小さなモデル検査器** で調べ、反例から修正を導いた過程を紹介します。

omxplayer のインストールや使い方は :doc:`Omxplayer` を参照してください。
そこで紹介している crontab からの起動は、本章で扱う「stdin が端末でない」条件に当たります。

背景と対象
----------

omxplayer とは
~~~~~~~~~~~~~~

omxplayer は Raspberry Pi の GPU (VideoCore IV) が持つハードウェアデコーダを
OpenMAX IL 経由で使う、コマンドラインの動画プレイヤーです。
pkgsrc では ``multimedia/omxplayer`` として提供されています。

* 配布元: https://github.com/popcornmix/omxplayer (コミット ``12b472ea``)
* pkgsrc: ``multimedia/omxplayer`` (Makefile v1.45, PKGREVISION 33)
* ``ONLY_FOR_PLATFORM= NetBSD-*-earm*hf``

ソフトウェアの層構造
~~~~~~~~~~~~~~~~~~~~

omxplayer は単独では動きません。GPU と通信するために次の層を使います。

.. code-block:: text

   +--------------------------------------------------+
   | omxplayer (C++, pthreads)                        |
   |   Keyboard / 映像 / 音声 / 字幕 の各スレッド      |
   +--------------------------------------------------+
   | raspberrypi-userland  (pkgsrc misc/raspberrypi-userland)
   |   libopenmaxil, libEGL, libbcm_host, libvcos     |
   |   libvchiq_arm  … completion_thread, RETRY マクロ |
   +-------------------- ioctl(2) --------------------+
   | NetBSD カーネル  sys/external/bsd/vchiq           |
   |   vchiq_arm.c (/dev/vchiq), vchiq_core.c         |
   +--------------------------------------------------+
   | VideoCore IV (GPU ファームウェア)                 |
   +--------------------------------------------------+

* userland は ``github.com/ebijun/raspberrypi-userland`` と
  pkgsrc が取得する ``jaredmcneill/userland`` が **同じコミット 734d76b**。
* カーネル側ドライバは Linux 版を移植したもので、
  ``XXXBSD`` のコメントが付いた NetBSD 固有の変更が入っている。

なぜ NetBSD 固有の部分を疑うのか
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

omxplayer は Linux (Raspbian) で大量に使われてきたソフトウェアです。
「Linux では落ちないのに NetBSD では落ちる」なら、まず疑うべきは
**NetBSD 向けに書き換えた部分** です。

* pkgsrc のパッチ (``patches/patch-*``)
* userland の ``#ifdef __NetBSD__`` の部分
* カーネルドライバの Linux 互換層 (``vchi_bsd.c``) と ``XXXBSD`` の部分

本資料の調査は、この方針で対象を絞り込んでいます。

手法: 小さなモデル検査器を自作する
----------------------------------

形式手法といっても重いツールは使わない
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

CBMC, TLA+ (TLC), SPIN などのツールが使えればそれが一番ですが、
今回の作業環境には入っていませんでした。
そこで **Python で数十〜百数十行のモデル検査器** を書きました。

やっていることは単純で、

1. 問題の箇所の振る舞いを **状態遷移** として書き下す
2. OS やハードウェアの振る舞い (システムコールの結果、シグナル、
   スレッドの実行順序) を **非決定的な選択** として扱う
3. すべての選択肢を **網羅的に探索** する
4. 各状態・各終端で **性質 (property)** を検査し、破れたら **反例 (トレース)** を出す

というものです。小さな問題なら状態数は数十〜数万で、一瞬で終わります。

使った 3 つの技法
~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 25 35 40

   * - 技法
     - 何を調べるか
     - 今回の適用先
   * - 有界モデル検査 (環境の全列挙)
     - 逐次コードが、あり得るすべての入力で安全か
     - Keyboard の入力処理 (モデル A)
   * - インターリーブの全探索 + ベクタクロック
     - スレッド間で同期なしの同時アクセス (データ競合) があるか
     - Keyboard スレッドとメインスレッド (モデル B)
   * - プロトコルの状態機械モデル
     - カーネルとユーザ空間の取り決め (契約) が守られるか
     - VCHIQ の ioctl (モデル C, D)

仕様はどこから持ってくるか
~~~~~~~~~~~~~~~~~~~~~~~~~~

モデルの「環境」の振る舞いは、推測ではなく **仕様やソースコード** から取りました。

* POSIX: ``select(2)`` は失敗時に fd 集合を **変更しない**
* NetBSD ``sys/kern/sys_generic.c``: ioctl の引数を ``copyout`` するのは
  ``error == 0`` のときだけ
* NetBSD ``vchi_bsd.c``: ``down_interruptible()`` は ``cv_wait_sig()`` で実装され、
  シグナルで ``-EINTR`` を返す

この「環境の仕様」をどこまで正確に書けるかが、検証の質を決めます。

限界
~~~~~

* モデルはコードを **人が手で抽象化** したもの。モデルとコードのずれは検証できない。
* 探索は **有界** (スレッド数 2、シグナル 2 回まで など)。
* 今回モデル化したのは、疑わしい箇所に絞った一部分だけ。

それでも「反例が具体的なトレースとして出る」ので、
バグの説明や修正の妥当性の確認には非常に役に立ちます。

調査 1: omxplayer の Keyboard スレッド
--------------------------------------

NetBSD 固有のパッチ
~~~~~~~~~~~~~~~~~~~

pkgsrc の ``patch-Keyboard.cpp`` は、Linux 向けの
「``VMIN=0`` にして ``getchar()`` を EOF まで回す」方式を、
``select()`` + ``ioctl(FIONREAD)`` で読む方式に書き換えています。
パッチ適用後のコードは次のとおりです。

.. code-block:: c++

   int Keyboard::Hit()
   {
     ...
     select(FD_SETSIZE, &fds, NULL, NULL, &timeo);   // 戻り値を見ていない
     return FD_ISSET(STDIN_FILENO, &fds);
   }

   void Keyboard::Process()
   {
     while(!m_bStop) {
       ...
       int ch[8];                 // 初期化なし
       int chnum, nb;             // nb も初期化なし
       if (Hit() == 0) continue;
       ioctl(STDIN_FILENO, FIONREAD, &nb);   // 戻り値を見ていない
       for (chnum = 0; chnum < nb && chnum < 8; chnum++)
         ch[chnum] = getchar();
       ...
       if (m_keymap[ch[0]] != 0)            // operator[] は要素を挿入する
         send_action(m_keymap[ch[0]]);
     }
   }

モデル A: 入力処理の有界モデル検査
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

環境の非決定性:

* ``select()``: タイムアウト / 読み込み可能 / エラー (EINTR、fd 集合はそのまま)
* ``ioctl(FIONREAD)``: 失敗 (``nb`` は書かれない) / 0 〜 10
* ``getchar()``: 文字 / EOF

検査する性質:

* P1: 初期化されていない変数を読まない
* P2: 配列の範囲外にアクセスしない
* P3: 入力がないときに ``m_keymap`` に要素を挿入しない
* P4: 入力がないときにアクションを送らない

結果:

.. literalinclude:: OmxplayerFormal/result_input.txt
   :language: text

``FIONREAD = 0`` は珍しい状況ではありません。stdin が ``/dev/null`` のとき、
パイプが閉じたとき、ssh が切れて端末がハングアップしたときに起きます。
このとき ``select()`` は常に「読み込み可能」を返すため、

* 初期化されていない ``ch[0]`` (多くの場合は前回のキーの値) でアクションを送り続ける
* ``std::map`` にゴミの要素を挿入し続ける
* CPU 100% のビジーループになる

という状態になります。

モデル B: スレッド間のデータ競合
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``Keyboard`` は **コンストラクタの中でスレッドを起動** します。
その直後にメインスレッドが設定を代入します。

.. code-block:: c++

   m_keyboard = new Keyboard();        // ここで Process() が走り出す
   m_keyboard->setKeymap(keymap);      // std::map の代入
   m_keyboard->setDbusName(m_dbus_name); // std::string の代入

両スレッドの操作の実行順序をすべて探索し、
``pthread_create`` / ``pthread_join`` を同期辺とする happens-before 関係を
ベクタクロックで追跡しました。順序付けられていない衝突アクセスがデータ競合です。

.. literalinclude:: OmxplayerFormal/result_threads.txt
   :language: text

``std::map`` を 2 つのスレッドが同時に書き換えると、赤黒木が壊れて
**ヒープ破壊からの不定なクラッシュ** になります。症状と一致します。

修正
~~~~~

* スレッドの起動をコンストラクタから外し、設定の後に ``Start()`` で起動する
* ``ch``, ``nb`` を初期化し、``select`` / ``ioctl`` の戻り値を確認する
* EOF を検出したら読み取りをやめる (ビジーループしない)
* ``m_keymap.find()`` を使い、要素を挿入しない
* ``m_action`` を ``std::atomic<int>`` にし、``exchange(-1)`` で読む
* シグナルハンドラでは端末設定を戻すだけにする
  (``pthread_join`` や libdbus は async-signal-safe ではない)

修正版のロジックでモデル A・B を再実行し、違反がないことを確認しました
(上の結果の「修正版」の部分)。

.. literalinclude:: OmxplayerFormal/patch-Keyboard.cpp
   :language: diff
   :caption: patches/patch-Keyboard.cpp

.. literalinclude:: OmxplayerFormal/patch-omxplayer.cpp
   :language: diff
   :caption: patches/patch-omxplayer.cpp

調査 2: userland と NetBSD カーネルの VCHIQ 契約
------------------------------------------------

VCHIQ は GPU (VideoCore) と ARM 側の通信路です。
userland の ``libvchiq_arm`` が ``/dev/vchiq`` に ioctl を発行し、
カーネルの ``vchiq_arm.c`` がそれを処理します。
ドライバは Linux 版からの移植なので、**Linux と NetBSD の ioctl の意味の違い** が
問題を起こしていないかを調べました。

Linux と NetBSD の ioctl の違い
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 30 35 35

   * -
     - Linux
     - NetBSD
   * - 戻り値
     - 正の値を返せる (受信サイズなど)
     - 0 か errno のみ
   * - 引数の書き戻し
     - ドライバが ``copy_to_user`` / ``put_user`` で **直接** 書く
     - カーネル内のコピーに書き、``error == 0`` のときだけ ``copyout``

NetBSD 版の userland とドライバは、1 つ目の違いには対応しています
(``DEQUEUE_MESSAGE`` のサイズを ``args.bufsize`` で返す、など)。
問題は 2 つ目です。

``sys/kern/sys_generic.c`` より:

.. code-block:: c

   if (error == 0 && (com&IOC_OUT) && size) {
           error = copyout(data, SCARG(uap, data), zero_size(size));

BLOCKING バルク転送とシグナル
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

カーネル (``vchiq_arm.c``, ``VCHIQ_IOC_QUEUE_BULK_*``) の動き:

1. BLOCKING モードで転送をキューに入れ、完了を待つ
2. 待っている間にシグナルが届くと、待機情報 (waiter) を
   ``bulk_waiter_list`` に **p_pid をキーにして** 保存する
3. ``pargs->mode = VCHIQ_BULK_MODE_WAITING`` と書いて ``-EINTR`` を返す
4. ユーザが WAITING モードで再発行すれば、保存した waiter で待ち直す

userland (``vchiq_lib.c``) の動き:

.. code-block:: c

   #define RETRY(r,x) do { r = x; } while ((r == -1) && (errno == EINTR))
   RETRY(ret, ioctl(service->fd, VCHIQ_IOC_QUEUE_BULK_TRANSMIT, &args));

NetBSD では手順 3 の ``pargs->mode`` が ``copyout`` されないため、
userland は **BLOCKING のまま同じ要求を再発行** します。

モデル C: 結果
~~~~~~~~~~~~~~

4 つの変種を比較しました。

* Linux 版ドライバ (参考): キーはスレッド ID、引数はエラー時も書き戻る
* NetBSD 現行: キーは p_pid、エラー時は書き戻らない
* NetBSD で copyout だけ直した場合
* NetBSD 修正案: キーを LWP にし、再発行された BLOCKING 要求を待機の再開として扱う

検査した性質:

* C1: 各要求につき転送はちょうど 1 回
* C2: 成功で戻るのは自分の転送が完了した後
* C3: デッドロックしない
* C4: waiter がリークしない

.. literalinclude:: OmxplayerFormal/result_kernel.txt
   :language: text

読み取れること:

* **NetBSD 現行**: シグナル 1 回で転送が重複する。2 回目の転送は
  VideoCore 側が読まないので、スレッドは永遠に待つ (デッドロック)。
* **copyout だけ直す**: 1 スレッドなら正しいが、2 スレッドだと
  **別スレッドの waiter を拾って早く戻る** (C2 違反)。
  NetBSD ではプロセス内の全スレッドが同じ p_pid を持つためで、
  DMA 中のバッファを解放・再利用する危険があります。
* **修正案**: すべての性質が成立。

omxplayer への影響
~~~~~~~~~~~~~~~~~~

* omxplayer は起動時に必ず ``blank_background()`` を呼び、
  ``vc_dispmanx_resource_write_data()`` → BLOCKING バルク転送を使う。
* 起きると **起動時のハング** になる。ただし転送は 4 バイトで、
  割り込まれる時間はごく短い。
* 再生中に使う OpenMAX IL (ILCS) と EGL/OpenVG は CALLBACK モードを使う。
  カーネルのコードを読むと、CALLBACK モードの EINTR は
  **キューに入れる前** にしか起きず、そのときは取り消されるので再発行しても安全。

つまり、このバグは本物だが、**再生中の不定クラッシュの主因である可能性は低い**
というのが結論です。

モデル D: AWAIT_COMPLETION
~~~~~~~~~~~~~~~~~~~~~~~~~~

userland の ``completion_thread`` は ``VCHIQ_IOC_AWAIT_COMPLETION`` で
GPU からの通知とメッセージを受け取ります。
NetBSD では件数 (``count``) と残りバッファ数 (``msgbufcount``) が
成功時にだけ返るため、ここも契約のずれがないかを検査しました。

* D1: 通知はちょうど 1 回ずつ届く
* D2: メッセージバッファを二重に使わない
* D3: 終了処理中でない限り ``completion_thread`` は止まらない

16376 通りの経路で違反はありませんでした。
なお ``EMSGSIZE`` は、userland のバッファ (4096 バイト) が
メッセージの最大サイズと同じなので起きません。

カーネル修正案
~~~~~~~~~~~~~~

.. literalinclude:: OmxplayerFormal/vchiq_arm-bulk_waiter.diff
   :language: diff
   :caption: sys/external/bsd/vchiq/dist/interface/vchiq_arm/vchiq_arm.c

userland 側や ioctl の ABI を変えずに済むのが利点です。

修正カーネルのビルド
--------------------

修正を当てたカーネルを Linux (Ubuntu) 上でクロスビルドしました。
NetBSD の ``build.sh`` は NetBSD 以外のホストでも動きます。

手順
~~~~~

.. code-block:: sh

   # ホストのコンパイラ (Ubuntu)
   sudo apt-get install build-essential zlib1g-dev

   # NetBSD-current のソース (GitHub ミラー)
   git clone --depth 1 https://github.com/NetBSD/src.git netbsd-src
   cd netbsd-src
   patch -p1 < vchiq_arm-bulk_waiter.diff

   # クロスツールチェーンと GENERIC カーネル (Pi 2/3/4 の 32bit)
   ./build.sh -U -u -j4 -m evbarm -a earmv7hf \
       -O ../obj.evbarm-earmv7hf -T ../tools.netbsd \
       tools kernel=GENERIC

* ``-U``: root 権限なしでビルド
* ``-m evbarm -a earmv7hf``: Raspberry Pi 2/3/4 (32bit) 向け
* ``GENERIC`` には ``vchiq0 at fdt?`` が含まれている

結果
~~~~~

* ビルドホスト: Ubuntu 26.04 (x86_64, 4 コア, gcc 15.2)
* ソース: NetBSD-current 11.99.11 (2026-11-28 の GitHub ミラー)
* ``tools`` とカーネルの 1 回目のビルド: 約 13 分
* 修正後のカーネルの再ビルド (ツールチェーンは再利用): 45 秒
* カーネルのビルド時の警告: 0 件

生成物 (``obj.evbarm-earmv7hf/sys/arch/evbarm/compile/GENERIC/``):

.. list-table::
   :header-rows: 1

   * - ファイル
     - サイズ
     - 用途
   * - ``netbsd``
     - 14.5 MB
     - ELF 形式のカーネル
   * - ``netbsd.img``
     - 12.7 MB
     - Raspberry Pi のファームウェアから直接起動するイメージ
   * - ``netbsd.ub``
     - 12.7 MB
     - U-Boot から起動するイメージ

修正が入っていることは、シンボルとバージョン文字列で確認できます。

.. code-block:: text

   $ armv7--netbsdelf-eabihf-nm netbsd | grep find_bulk_waiter
   8008f4e4 t find_bulk_waiter
   $ strings netbsd | grep "NetBSD 11.99"
   NetBSD 11.99.11 (GENERIC) #0: Sun Nov 29 05:33:38 UTC 2026

1 回目はコンパイルエラーになった
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

最初のビルドは ``vchiq_arm.c`` のコンパイルエラーで止まりました。
追加した ``find_bulk_waiter()`` を ``struct vchiq_instance_struct`` の定義より
前に置いたため、構造体の中身が分からなかったのが原因です。
関数を定義の後ろに移して解決しました (本資料の差分は修正後のものです)。

モデル検査で確かめられるのは **ロジック** だけで、
**実際のコードがコンパイルできるか、モデルとコードが一致しているか** は
別に確かめる必要がある、というよい例になりました。

Pi へのインストール
~~~~~~~~~~~~~~~~~~~

Raspberry Pi のファームウェアは、FAT 領域 (NetBSD では ``/boot``) の
``config.txt`` の ``kernel=`` 行に書かれたファイルを読み込みます。
まずどのファイルから起動しているかを確認し、それを置き換えます。

.. code-block:: sh

   # Pi 上で
   grep kernel= /boot/config.txt       # 例: kernel=netbsd.img
   cp /boot/netbsd.img /boot/netbsd.img.old
   cp netbsd.img /boot/netbsd.img
   cp /netbsd /netbsd.old              # ELF 版もそろえておく (ksyms やデバッグ用)
   cp netbsd /netbsd
   reboot

起動しなかったときは、SD カードを別のマシンにつなぎ、
FAT 領域の ``netbsd.img.old`` を ``netbsd.img`` に戻します。

まとめ
------

分かったこと
~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 25 40 35

   * - 層
     - 見つかった問題
     - 不定クラッシュとの関係
   * - omxplayer (pkgsrc パッチ)
     - Keyboard スレッドのデータ競合、EOF 時の未初期化変数の読み出しとビジーループ
     - **最有力**。``std::map`` / ``std::string`` の同時書き込みはヒープ破壊になる
   * - userland ↔ カーネル
     - EINTR 時に ``mode = WAITING`` が copyout されず、BLOCKING 転送が重複する。
       waiter のキーが p_pid
     - 起動時のハングの原因になりうるが、再生中のクラッシュとの関係は薄い
   * - AWAIT_COMPLETION
     - 問題なし
     - ―

学んだこと
~~~~~~~~~~

* **移植で書き換えた部分を疑う** のは効率がよい。
  今回見つかった問題はすべて NetBSD 向けに書き換えた部分にあった。
* **OS の意味論の違い** (ioctl の copyout のタイミング、p_pid と LWP) は、
  コードを一行ずつ読んでも見落としやすい。
  「環境」をモデルとして明示的に書くと、ずれが反例として現れる。
* 形式手法は大がかりなツールがなくても始められる。
  100 行程度のスクリプトでも、反例が具体的なトレースで出るのは強力。
* **修正案も同じモデルで検査** できるので、直したつもりで別の問題を
  作っていないかを確かめられる (例: copyout だけ直すと C2 違反が出る)。

今後
~~~~~

* 修正した omxplayer とカーネルを実機で長時間動かして確認する
* 映像・音声・字幕スレッド (上流コード) も同じ方法で検査する
* カーネルの修正を NetBSD に報告する (send-pr)
* pkgsrc の omxplayer の修正を pkgsrc に報告する

付録: 検証スクリプト
--------------------

すべて Python 3 の標準ライブラリだけで動きます。

.. code-block:: sh

   python3 model_keyboard_input.py
   python3 model_keyboard_threads.py
   python3 model_vchiq_kernel.py

モデル A: Keyboard の入力処理
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. literalinclude:: OmxplayerFormal/model_keyboard_input.py
   :language: python

モデル B: Keyboard のデータ競合
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. literalinclude:: OmxplayerFormal/model_keyboard_threads.py
   :language: python

モデル C/D: VCHIQ の ioctl 契約
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. literalinclude:: OmxplayerFormal/model_vchiq_kernel.py
   :language: python

参照したソース
~~~~~~~~~~~~~~

* omxplayer: https://github.com/popcornmix/omxplayer (コミット 12b472ea)
* pkgsrc ``multimedia/omxplayer``, ``misc/raspberrypi-userland``
* raspberrypi-userland: https://github.com/ebijun/raspberrypi-userland (コミット 734d76b)
* NetBSD-current (11.99.11): ``sys/external/bsd/vchiq``, ``sys/kern/sys_generic.c``

