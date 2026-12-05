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
     - Keyboard スレッドとメインスレッド (モデル B)、映像・音声スレッド (モデル E, F)、
       字幕スレッド (モデル G)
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

調査 3: 映像・音声スレッド
--------------------------

調査 1・2 は NetBSD 向けに書き換えた部分を対象にしました。
調査 3 では、上流 (Linux 版) と共通のコードである映像・音声のデコードスレッド
(``OMXPlayerVideo`` / ``OMXPlayerAudio``) を同じ方法で調べました。

スレッドの構造
~~~~~~~~~~~~~~

* メインスレッドが ``AddPacket()`` でパケットをキューに入れ、
  映像・音声スレッドが ``Process()`` で取り出してデコードする
* ロックはキュー用の ``m_lock`` とデコーダ用の ``m_lock_decoder`` の 2 つ
* シークするとメインスレッドが ``Flush()`` でキューを空にし、
  ``m_flush`` フラグでスレッドが持っているパケットを捨てさせる
* 音声は、再生中に形式 (チャンネル数、サンプルレートなど) が変わると、
  音声スレッドがデコーダ (``m_decoder``) を ``delete`` して作り直す

小さなスレッド・インタプリタ
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

調査 1 のモデル B より複雑な同期 (mutex、条件変数、join) を扱うため、
各スレッドを命令列として書き、全インターリーブを探索する小さなインタプリタを作りました。
条件変数は POSIX の仕様どおり **spurious wakeup** (理由のない起床) も起きるものとしています。

.. code-block:: python

   w = Prog()
   w.label("L0")
   w.add(lock("m"))
   enter, reacq = cond_wait_if(lambda s, t: not (s["stop"] or s["abort"])
                               and not s["queue"], "m", "キュー空")
   w.add(enter); w.add(reacq)
   ...

モデル E: シーク時のパケットの扱い
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

メインスレッドが「パケット 1, 2 を追加 → シーク (``Flush``) → パケット 3, 4 を追加 →
EOF を待つ → ``Close``」と動くときの全インターリーブを探索しました。

* E1: デッドロックしない
* E2: シーク後に追加したパケットはちょうど 1 回デコードされる
* E3: シーク前のパケットは ``Flush`` の後にデコードされない
* E4: 全パケットがちょうど 1 回解放される

見つかった問題:

* **映像 (E3)**: シークの後にメインスレッドが呼ぶ ``Reset()`` が、
  ロックなしで ``m_flush = false`` にする。
  シークの瞬間にスレッドが持っていた **古いパケットが、シーク後にデコード** される。
* **音声 (E2)**: スレッドがパケットを持っていないときにシークすると
  ``m_flush`` が残り、**シーク後の最初のパケットが捨てられる**。

どちらも落ちはしませんが、シーク直後の映像や音声が乱れる原因になります。

モデル F: 音声デコーダの寿命
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

メインスレッドは 20ms ごとに ``GetCacheTotal()`` を呼びます。中身は次のとおりで、ロックを取っていません。

.. code-block:: c++

   double OMXPlayerAudio::GetCacheTotal()
   {
     if(m_decoder)
       return m_decoder->GetCacheTotal();
     ...

一方、音声スレッドは形式が変わると ``CloseDecoder()`` で ``m_decoder`` を ``delete`` し、作り直します。
作り直しに失敗すると ``Decode()`` が false を返し、同じパケットで再試行します。

* F1: 解放済みのオブジェクトを使わない
* F2: NULL を参照しない

見つかった問題 (いずれもプロセスが落ちる):

* **F1**: ``if(m_decoder)`` の確認の後に音声スレッドが ``delete`` すると、
  **解放済みのデコーダのメソッドを呼ぶ** (use-after-free、7 手の反例)
* **F2**: 確認の後に ``m_decoder`` が NULL になり、**NULL を参照する**
* **F2**: 作り直しに失敗した後の再試行で、**NULL の** ``m_pAudioCodec`` / ``m_decoder`` **を参照する**

音声の形式が途中で変わるのは、TV の録画や IPTV のストリーム
(AC3 の 5.1ch と 2ch の切り替えなど) でよく起きます。
「ストリームによって、ときどき落ちる」という症状と合います。

結果
~~~~

.. literalinclude:: OmxplayerFormal/result_player.txt
   :language: text

修正
~~~~

* ``m_decoder`` を守る小さな mutex (``m_lock_decoder_ptr``) を追加する

  * デコーダは初期化が終わってから、ロックの下で公開する
  * 外すときはロックの下で NULL にしてから、ロックの外で ``delete`` する
  * メインスレッドから呼ぶ getter / setter はロックの下で使う

* 作り直しに失敗した後はパケットを捨て、デコーダに触らない
  (メインスレッドは ``Error()`` を見て終了する)
* パケットをキューから取り出すときに ``m_flush = false`` にし、
  ``Reset()`` では ``m_flush`` に触らない

修正版も同じモデルで検査し、E1〜E4、F1・F2 のすべてが成立しました。
モデル F の修正版は、パッチのとおりに「外すときと公開するときだけ短くロックを取る」形で書いています。

.. literalinclude:: OmxplayerFormal/patch-OMXPlayerAudio.cpp
   :language: diff
   :caption: patches/patch-OMXPlayerAudio.cpp

.. literalinclude:: OmxplayerFormal/patch-OMXPlayerAudio.h
   :language: diff
   :caption: patches/patch-OMXPlayerAudio.h

.. literalinclude:: OmxplayerFormal/patch-OMXPlayerVideo.cpp
   :language: diff
   :caption: patches/patch-OMXPlayerVideo.cpp

コンパイルの確認
~~~~~~~~~~~~~~~~

カーネルのときの教訓から、パッチを当てたファイルがコンパイルできるかも確かめました。
ただし Ubuntu の ffmpeg は omxplayer が使う ffmpeg3 より新しく、
元のコードからもエラーが出ます。そこで **修正前と修正後のファイルで出るエラーを比べ**、
修正で新しく増えたエラーがないことを確認しました。
NetBSD 上でのビルドはまだ確認していません。

調査 4: 字幕スレッド
--------------------

設計の違い: メッセージパッシング
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

字幕スレッド (``OMXPlayerSubtitles``) は、映像・音声スレッドとは作りが違います。

* 描画用の状態 (字幕のリスト ``subtitles``、次に表示する位置 ``next_index``、
  レンダラ) は、``RenderLoop()`` の **ローカル変数** だけで持つ
* メインスレッドとは、ロック付きのメールボックス (``utils/Mailbox.h``) で
  **メッセージをやり取りするだけ** (``Push``, ``Flush``, ``SetDelay``, ``DisplayText`` など)

映像・音声スレッドで問題になった「ロックなしで共有オブジェクトを触る」箇所がありません。

モデル G-a: データ競合
~~~~~~~~~~~~~~~~~~~~~~

コードからメインスレッドと字幕スレッドの共有変数へのアクセスを抜き出し、
mutex の解放→獲得と、スレッドの生成・join を同期辺として、
ベクタクロックでデータ競合を調べました。結果は **違反なし** です。

.. note::

   最初の実行では ``messages_`` の競合が報告されました。
   調べると、モデル検査器が 2 つのスレッドの次の状態を作るときに
   ロックの状態を共有してしまう **検査器側のバグ** による誤検出でした。
   反例が出たら、まずモデルと検査器を疑うことも大切です。

モデル G-b: 描画ループのロジック
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

描画ループは、字幕のリストが変わったときなどに ``prev_now = INT_MAX`` という
**番兵の値** を入れ、次の反復で ``now < prev_now`` となることを利用して計算し直します。

.. code-block:: c++

   [&](Message::Flush&& args)
   {
     subtitles = std::move(args.subtitles);   // リストが短くなることがある
     prev_now = INT_MAX;
   },
   ...
   if(now < prev_now || (have_next && subtitles[next_index].stop <= now))
     Reset(now);

メインスレッドの操作 (字幕パケットの追加、シーク、表示の切り替え、ストリームや外部字幕の切り替え、
遅延の変更、OSD 表示) が送るメッセージと、描画ループの反復 (時刻は非決定的に選び、
シークで戻る場合も含む) を組み合わせて探索し、次を検査しました。

* G1: ``subtitles[next_index]`` を読むとき ``next_index < subtitles.size()``
* G2: ``Reset()`` で使う ``upper_bound()`` の前提 (``subtitles`` が ``stop`` の昇順)

結果:

* 現実的な時刻の範囲では **違反なし**
* 時刻 ``now`` が ``INT_MAX`` になると番兵と区別できず、
  短くなったリストの **範囲外を読む** (G1 違反)

時刻はミリ秒なので、``INT_MAX`` になるのは再生位置が約 24.8 日を超えたときだけです。
実際には起きない **潜在的な弱点** ですが、番兵の値が実際の値と衝突しうる、という典型的なパターンです。

.. literalinclude:: OmxplayerFormal/result_subtitles.txt
   :language: text

コードを読んで見つけたこと
~~~~~~~~~~~~~~~~~~~~~~~~~~

* ``GetTextLines()`` が ``GetOverlay()`` で受け取ったオブジェクトを解放していない。
  字幕パケットごとに数百バイトのメモリリーク (落ちる原因にはならない)
* ``assert`` で止まる箇所はない
  (字幕のデコードは常に ``OC_OVERLAY`` を返す。OSD がオンなら字幕は必ず Open される)

修正
~~~~

* 番兵の値の代わりに ``need_reset`` フラグを使う
* ``GetTextLines()`` で受け取ったオブジェクトを解放する

修正版のモデルでは、時刻に ``INT_MAX`` を含めても違反はありませんでした。

.. literalinclude:: OmxplayerFormal/patch-OMXPlayerSubtitles.cpp
   :language: diff
   :caption: patches/patch-OMXPlayerSubtitles.cpp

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

実機での起動確認
~~~~~~~~~~~~~~~~

2026-11-29 に、Raspberry Pi 3 Model B で修正カーネルが起動することを確認しました。
dmesg から関係する行を抜き出します。

.. code-block:: text

   NetBSD 11.99.11 (GENERIC) #0: Sun Nov 29 05:33:38 UTC 2026
   total memory = 948 MB
   simplebus0 at armfdt0: Raspberry Pi 3 Model B Rev 1.2
   cpu0 at cpus0: 600 MHz Cortex-A53 r0p4 (Cortex V8A core)
   ...
   vchiq0 at simplebus1: BCM2835 VCHIQ
   ...
   root on ld0a dumps on ld0b
   vchiq0: interrupting on icu irq 66
   vchiq: vchiq_init_state: slot_zero = 0xbb1e0000, is_master = 0
   vchiq: local ver 8 (min 3), remote ver 8.
   vcaudio0 at vchiq0: auds
   audio0 at vcaudio0: playback

* バージョン文字列が、ビルドしたカーネルと一致している
* ``vchiq0`` が認識され、GPU ファームウェアとの通信が確立している
  (``local ver 8 (min 3), remote ver 8``)
* vchiq を経由する音声デバイス (``vcaudio0``, ``audio0``) も使えている

dmesg には ``WARNING: 3 errors while detecting hardware`` (``syscon0``, ``mmcpwrseq0``, ``uhub0``) や
``sdmmc0: direct I/O error 5`` も出ていました。修正したのは vchiq の ioctl の処理だけなので、
これらは今回の修正とは関係ないと考えていますが、修正前のカーネルの dmesg とは比べていません。

次に、vchiq の ioctl を実際に使う ``vcgencmd`` で、GPU ファームウェアの版を取得しました。

.. code-block:: text

   $ vcgencmd version
   VCHI initialization failed
   $ su
   # vcgencmd version
   Feb 11 2026 18:31:36
   Copyright (c) 2012 Broadcom
   version ce768004a1c9657e60b33b0cc413d8e07320cb0d (clean) (release) (start)

* root では成功し、修正したドライバで ioctl のやり取りが動いている
* 一般ユーザーで失敗するのは、``/dev/vchiq`` が ``crw------- root wheel`` で
  root 以外は開けないため (今回の修正とは関係ない)。omxplayer も同じく root が必要

.. note::

   一般ユーザーで使う場合は、例えば ``chgrp wheel /dev/vchiq; chmod 660 /dev/vchiq``
   のように権限を与えます。そのグループのユーザーが GPU と直接やり取りできるようになるので、
   どのグループに許可するかは使い方に合わせて決めてください。

まだ確認していないのは、修正した omxplayer を実機でビルドして再生すること、
特に今回直した経路 (起動時の ``blank_background()``、シーク、音声形式の変化、
stdin が端末でない場合) を通すことです。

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
     - **有力**。``std::map`` / ``std::string`` の同時書き込みはヒープ破壊になる
   * - omxplayer (上流と共通の音声スレッド)
     - 形式変更時の ``m_decoder`` の解放後使用と NULL 参照
     - **有力**。音声形式が途中で変わるストリームで落ちる
   * - omxplayer (上流と共通の映像・音声スレッド)
     - シーク時に古いパケットをデコードする / 新しいパケットを捨てる
     - 落ちはしないが、シーク直後の再生が乱れる
   * - omxplayer (上流と共通の字幕スレッド)
     - 番兵 ``INT_MAX`` の衝突 (約 24.8 日で起きる)、字幕ごとのメモリリーク
     - なし。メッセージパッシングでデータ競合もない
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
  調査 1・2 で見つかった問題は NetBSD 向けに書き換えた部分にあった。
* ただし **上流のコードも安全とは限らない**。
  調査 3 では、Linux でも使われているコードからプロセスが落ちるバグが見つかった。
* **OS の意味論の違い** (ioctl の copyout のタイミング、p_pid と LWP) は、
  コードを一行ずつ読んでも見落としやすい。
  「環境」をモデルとして明示的に書くと、ずれが反例として現れる。
* 形式手法は大がかりなツールがなくても始められる。
  100 行程度のスクリプトでも、反例が具体的なトレースで出るのは強力。
* **修正案も同じモデルで検査** できるので、直したつもりで別の問題を
  作っていないかを確かめられる (例: copyout だけ直すと C2 違反が出る)。
* **設計で安全性は大きく変わる**。状態を共有する映像・音声スレッドには
  落ちるバグがあり、メッセージパッシングの字幕スレッドにはなかった。
* 反例が出たら **モデルと検査器も疑う**。
  調査 4 の最初の反例は、検査器のバグによる誤検出だった。

今後
~~~~~

* 修正した omxplayer を実機でビルドし、長時間動かして確認する
  (修正カーネルは Raspberry Pi 3 Model B で起動を確認済み)
* 映像・音声・字幕スレッドの修正を上流 (popcornmix/omxplayer) に報告する
* カーネルの修正を NetBSD に報告する (send-pr)
* pkgsrc の omxplayer の修正を pkgsrc に報告する

付録: 検証スクリプト
--------------------

すべて Python 3 の標準ライブラリだけで動きます。

.. code-block:: sh

   python3 model_keyboard_input.py
   python3 model_keyboard_threads.py
   python3 model_vchiq_kernel.py
   python3 model_player_threads.py
   python3 model_subtitles.py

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

モデル E/F: 映像・音声スレッド
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. literalinclude:: OmxplayerFormal/model_player_threads.py
   :language: python

モデル G: 字幕スレッド
~~~~~~~~~~~~~~~~~~~~~~

.. literalinclude:: OmxplayerFormal/model_subtitles.py
   :language: python

参照したソース
~~~~~~~~~~~~~~

* omxplayer: https://github.com/popcornmix/omxplayer (コミット 12b472ea)
* pkgsrc ``multimedia/omxplayer``, ``misc/raspberrypi-userland``
* raspberrypi-userland: https://github.com/ebijun/raspberrypi-userland (コミット 734d76b)
* NetBSD-current (11.99.11): ``sys/external/bsd/vchiq``, ``sys/kern/sys_generic.c``

