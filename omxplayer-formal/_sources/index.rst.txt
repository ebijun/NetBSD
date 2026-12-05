======================================================
NetBSD 上の omxplayer 不定クラッシュを形式手法で調べる
======================================================

Raspberry Pi + pkgsrc + 小さなモデル検査器

.. revealjs-notes::

   omxplayer が NetBSD でときどき落ちる問題を、
   アプリ・ライブラリ・カーネルの3層にわたって調べた話です。

問題
====

omxplayer がときどき落ちる
--------------------------

* Raspberry Pi の GPU (VideoCore IV) で動画を再生するプレイヤー
* pkgsrc ``multimedia/omxplayer`` (``NetBSD-*-earm*hf`` 専用)
* NetBSD で使っていると **不定に落ちる**

  * 再現条件が分からない
  * Linux (Raspbian) では大量に使われているのに

ソフトウェアの 3 層
-------------------

.. code-block:: text

   +----------------------------------------------+
   | omxplayer (C++, pthreads)                    |
   |   Keyboard / 映像 / 音声 / 字幕 スレッド      |
   +----------------------------------------------+
   | raspberrypi-userland                         |
   |   libopenmaxil, libEGL, libvchiq_arm ...     |
   +------------------ ioctl(2) ------------------+
   | NetBSD カーネル  sys/external/bsd/vchiq       |
   +----------------------------------------------+
   | VideoCore IV (GPU ファームウェア)             |
   +----------------------------------------------+

どこを疑うか
------------

Linux では落ちない → **NetBSD 向けに書き換えた部分** を疑う

* pkgsrc の ``patches/patch-*``
* userland の ``#ifdef __NetBSD__``
* カーネルドライバの ``XXXBSD`` と Linux 互換層 ``vchi_bsd.c``

手法
====

小さなモデル検査器を自作
------------------------

CBMC も TLA+ も SPIN も入っていない → **Python で 100 行程度**

1. 疑わしい箇所を **状態遷移** として書く
2. OS の振る舞いを **非決定的な選択** にする

   * システムコールの結果、シグナル、スレッドの実行順序

3. すべての選択肢を **網羅的に探索**
4. **性質** が破れたら **反例 (トレース)** を出す

使った 3 つの技法
-----------------

.. list-table::
   :header-rows: 1

   * - 技法
     - 適用先
   * - 有界モデル検査 (環境の全列挙)
     - Keyboard の入力処理 (A)
   * - インターリーブ全探索 + ベクタクロック
     - Keyboard のデータ競合 (B)
   * - プロトコルの状態機械
     - VCHIQ の ioctl 契約 (C, D)

環境の仕様はソースから取る
--------------------------

* POSIX: ``select()`` は失敗時に fd 集合を **変更しない**
* NetBSD ``sys_generic.c``: ioctl 引数の ``copyout`` は
  ``error == 0`` のときだけ
* NetBSD ``vchi_bsd.c``: ``down_interruptible()`` は
  ``cv_wait_sig()`` → シグナルで ``-EINTR``

.. revealjs-notes::

   モデルの質は「環境」をどれだけ正確に書けるかで決まります。

調査1: Keyboard スレッド
========================

pkgsrc のパッチ後のコード
-------------------------

.. code-block:: c++

   int Keyboard::Hit() {
     select(FD_SETSIZE, &fds, NULL, NULL, &timeo); // 戻り値を見ない
     return FD_ISSET(STDIN_FILENO, &fds);
   }
   void Keyboard::Process() {
     while (!m_bStop) {
       int ch[8];          // 初期化なし
       int chnum, nb;      // 初期化なし
       if (Hit() == 0) continue;
       ioctl(STDIN_FILENO, FIONREAD, &nb);   // 戻り値を見ない
       for (chnum = 0; chnum < nb && chnum < 8; chnum++)
         ch[chnum] = getchar();
       if (m_keymap[ch[0]] != 0)   // operator[] は要素を挿入する
         send_action(m_keymap[ch[0]]);
     }
   }

モデル A: 入力処理
------------------

``select`` × ``FIONREAD`` × ``getchar`` の結果を全列挙 (3072 経路)

.. code-block:: text

   違反: P1: 未初期化の ch[0] を m_keymap の添字に使用
      反例: select=ready, FIONREAD=0, getchar=[]
   違反: P1: 未初期化の nb を読んだ (ioctl 失敗)
   違反: P3: 入力なしで m_keymap[ゴミ値] が要素を挿入しうる
   違反: P4: 入力なしでゴミ値に対応するアクションを送りうる

``FIONREAD = 0`` は **stdin が EOF** のとき

* ``/dev/null``、閉じたパイプ、ssh 切断で現実に起きる
* 前回のキーを送り続ける + map が膨らむ + CPU 100%

モデル B: データ競合
--------------------

.. code-block:: c++

   m_keyboard = new Keyboard();          // コンストラクタ内でスレッド起動
   m_keyboard->setKeymap(keymap);        // std::map を代入
   m_keyboard->setDbusName(m_dbus_name); // std::string を代入

.. code-block:: text

   データ競合: m_keymap
     main:spawn -> kbd:m_keymap(W) -> ... -> main:m_keymap(W)
   データ競合: m_dbus_name
   データ競合: m_action

``std::map`` の同時書き換え → 赤黒木の破壊 → **ヒープ破壊で不定に落ちる**

修正
----

* スレッドは設定の後に ``Start()`` で起動
* ``ch`` / ``nb`` を初期化、``select`` / ``ioctl`` の戻り値を確認
* EOF なら読み取りをやめる
* ``m_keymap.find()`` で挿入しない
* ``m_action`` は ``std::atomic<int>``
* シグナルハンドラでは端末設定を戻すだけ

**同じモデルで修正版を検査 → 違反なし**

調査2: VCHIQ のカーネル契約
===========================

Linux と NetBSD の ioctl の違い
-------------------------------

.. list-table::
   :header-rows: 1

   * -
     - Linux
     - NetBSD
   * - 戻り値
     - 正の値 (サイズ) を返せる
     - 0 か errno
   * - 引数の書き戻し
     - ドライバが直接書く
     - ``error == 0`` のときだけ ``copyout``

.. code-block:: c

   /* sys/kern/sys_generic.c */
   if (error == 0 && (com&IOC_OUT) && size) {
           error = copyout(data, SCARG(uap, data), zero_size(size));

BLOCKING バルク転送 + シグナル
------------------------------

カーネル:

1. 転送をキューに入れて完了を待つ
2. シグナル → waiter を **p_pid をキーに** 保存
3. ``pargs->mode = WAITING`` と書いて ``EINTR``

userland:

.. code-block:: c

   #define RETRY(r,x) do { r = x; } while ((r == -1) && (errno == EINTR))

NetBSD では ``mode = WAITING`` が **届かない**
→ BLOCKING のまま **同じ転送を再発行**

モデル C: 反例
--------------

.. code-block:: text

   == NetBSD 現行 [スレッド1]
   違反: C1 同一要求の転送が 2 回キューされた
   違反: C3 デッドロック
      T0: bulk0 をキュー
   -> T0: 待ち中にシグナル, mode=WAITING (copyout されず)
   -> VC: bulk0 を転送完了
   -> T0: ioctl(BLOCKING) bulk1 をキュー   ← 重複
   -> (bulk1 は誰も読まない) 永久に待つ

copyout だけ直すと?
-------------------

.. code-block:: text

   == NetBSD + copyout だけ直した場合 [スレッド2]
   違反: C2 他スレッドの転送完了で戻った
      T1: bulk0 をキュー -> T1: シグナル, waiter 保存 (key=pid)
   -> T0: bulk1 をキュー -> T0: シグナル, waiter 保存 (key=pid)
   -> T0: ioctl(WAITING) resume waiter(bulk0)  ← T1 のもの
   -> T0: bulk0 の完了で成功復帰 (自分のバッファは DMA 中)

NetBSD では **全スレッドが同じ p_pid**

修正案と検証結果
----------------

* waiter のキーを **LWP** (``l_lid``) にする
* 同じ LWP が同じ BLOCKING 要求を再発行したら、保存した waiter を再開
* userland と ABI は変更不要

.. list-table::
   :header-rows: 1

   * - 変種
     - C1 重複
     - C2 取り違え
     - C3 デッドロック
   * - Linux 版
     - ○
     - ○
     - ○
   * - NetBSD 現行
     - ✕
     - ○
     - ✕
   * - copyout だけ修正
     - ○
     - ✕
     - ○
   * - **修正案**
     - ○
     - ○
     - ○

omxplayer への影響
------------------

* 起動時の ``blank_background()`` が BLOCKING 転送を使う

  * 起きると **起動時のハング** (4 バイトなので確率は低い)

* 再生中の OpenMAX / EGL は CALLBACK モード

  * EINTR はキュー投入前だけ → 再発行しても安全

* AWAIT_COMPLETION (モデル D, 16376 経路) は問題なし

→ 本物のバグだが **再生中のクラッシュの主因ではなさそう**

修正カーネルをビルド
--------------------

.. code-block:: sh

   ./build.sh -U -u -j4 -m evbarm -a earmv7hf tools kernel=GENERIC

* Ubuntu 上でクロスビルド: tools + kernel で約 13 分
* 1 回目は **コンパイルエラー** (関数を構造体の定義より前に置いた)

  * モデル検査で確かめたのは **ロジックだけ**
  * コードとして正しいかは別に確かめる必要がある

* 直して再ビルド 45 秒、警告 0 件 → ``netbsd.img`` (12.7 MB)

実機で起動
----------

Raspberry Pi 3 Model B (2026-11-29)

.. code-block:: text

   NetBSD 11.99.11 (GENERIC) #0: Sun Nov 29 05:33:38 UTC 2026
   vchiq0 at simplebus1: BCM2835 VCHIQ
   vchiq: local ver 8 (min 3), remote ver 8.
   vcaudio0 at vchiq0: auds
   audio0 at vcaudio0: playback

* ``vcgencmd version`` (root) → GPU ファームウェアの版を取得できた

  * 一般ユーザーは失敗: ``/dev/vchiq`` が ``crw------- root wheel``

* 修正した omxplayer の再生テストは **これから**

調査3: 映像・音声スレッド
=========================

上流のコードも調べる
--------------------

* 調査 1・2 は NetBSD 向けに書き換えた部分
* 調査 3 は **Linux と共通** の ``OMXPlayerVideo`` / ``OMXPlayerAudio``

.. code-block:: text

   main:   AddPacket() --push--> [ queue ] --pop--> Process(): Decode()
           Flush() (シーク)                          映像 / 音声スレッド
           GetCacheTotal() (20ms ごと)

* mutex 2 つ + 条件変数 → **小さなスレッド・インタプリタ** を書いて全探索
* 条件変数は **spurious wakeup** もありにする (POSIX の仕様どおり)

モデル F: 音声デコーダの寿命
----------------------------

.. code-block:: c++

   double OMXPlayerAudio::GetCacheTotal()   // メインスレッド, ロックなし
   {
     if(m_decoder)
       return m_decoder->GetCacheTotal();

音声の形式が変わると、音声スレッドが ``delete m_decoder`` して作り直す

.. code-block:: text

   T0: GetCacheTotal: if (m_decoder)
   T0: m_decoder を再読み込み
   T1: CloseDecoder: delete m_decoder; m_decoder=NULL
   T1: CloseAudioCodec -> OpenAudioCodec ...
   T0: m_decoder->GetCacheTotal()      ← use-after-free

作り直しに失敗すると、再試行で **NULL を参照**

→ 音声形式が途中で変わるストリーム (TV 録画、IPTV) で **落ちる**

モデル E: シーク
----------------

.. code-block:: text

   映像 (E3): シーク前のパケットがシーク後にデコードされる
     T1: pop pkt1 -> T0: Flush -> T0: Reset: m_flush=false (ロックなし)
     -> T1: Decode(pkt1)

   音声 (E2): シーク後の最初のパケットが捨てられる
     T0: Flush (スレッドはパケットなし) -> T0: AddPacket(3)
     -> T1: pop pkt3 (m_flush=True) -> T1: flush で破棄 pkt3

落ちはしないが、シーク直後の再生が乱れる

修正と検証結果
--------------

* ``m_decoder`` 用の小さな mutex

  * 初期化してから公開、ロックの下で外してから ``delete``
  * getter / setter はロックの下で使う

* 作り直しに失敗したらパケットを捨てる
* pop したときに ``m_flush = false``、``Reset()`` では触らない

.. list-table::
   :header-rows: 1

   * -
     - 現行
     - 修正版
   * - 映像 (E1-E4)
     - E3 違反
     - ○
   * - 音声 (E1-E4)
     - E2 違反
     - ○
   * - 音声デコーダ (F1, F2)
     - UAF, NULL 参照
     - ○

調査4: 字幕スレッド
===================

設計が違う: メッセージパッシング
--------------------------------

.. code-block:: text

   main:  AddPacket / Flush / SetVisible / SetDelay ...
            |  send(Push / Flush / SetDelay / DisplayText)
            v
        [ Mailbox (mutex + condition_variable) ]
            |  receive
            v
   字幕スレッド: RenderLoop() のローカル変数だけで描画

* 状態を **共有しない** → ロックなしで触る箇所がない
* G-a: ベクタクロックでデータ競合を検査 → **違反なし**

  * 最初は競合が出た → **検査器のバグ** による誤検出だった

番兵の値が実際の値と衝突する
----------------------------

.. code-block:: c++

   [&](Message::Flush&& args) {
     subtitles = std::move(args.subtitles);   // 短くなることがある
     prev_now = INT_MAX;                      // 番兵
   },
   ...
   if(now < prev_now || (have_next && subtitles[next_index].stop <= now))

.. code-block:: text

   G-b: 現実的な時刻 (シークで戻る場合を含む)  → 違反なし (16 万状態)
        時刻 now = INT_MAX を含めると          → subtitles の範囲外を読む

* ``INT_MAX`` ミリ秒 = 約 **24.8 日** → 実際には起きない潜在的な弱点
* 修正: 番兵の代わりに ``need_reset`` フラグ → 違反なし
* ついでに: 字幕ごとに ``COMXOverlayText`` がリーク → 解放する

まとめ
======

分かったこと
------------

.. list-table::
   :header-rows: 1

   * - 層
     - 問題
     - 不定クラッシュとの関係
   * - omxplayer (NetBSD パッチ)
     - Keyboard のデータ競合、EOF 時の未初期化読み出し
     - **有力**
   * - omxplayer (上流と共通)
     - 音声デコーダの解放後使用、シーク時のパケットの扱い
     - **有力** (音声形式が変わるストリーム)
   * - omxplayer 字幕
     - 番兵の衝突 (24.8 日)、メモリリーク
     - なし
   * - userland ↔ カーネル
     - EINTR 時に BLOCKING 転送が重複、waiter キーが p_pid
     - 起動時ハングの原因になりうる
   * - AWAIT_COMPLETION
     - なし
     - ―

学んだこと
----------

* **移植で書き換えた部分** を疑うのは効率がよい
* ただし **上流のコードも安全とは限らない** (調査 3)
* **設計で安全性が変わる**: 共有する映像・音声 vs メッセージパッシングの字幕
* 反例が出たら **モデルと検査器も疑う** (調査 4)
* **OS の意味論の違い** (copyout のタイミング、p_pid と LWP) は読むだけでは見落としやすい
* 形式手法は **100 行のスクリプト** からでも始められる
* 修正案も同じモデルで検査できる

  * 「copyout だけ直す」と別のバグ (C2) が出ることが分かった

今後
----

* 修正した omxplayer を実機で長時間テスト (カーネルは Pi 3 で起動を確認済み)
* NetBSD (send-pr)、pkgsrc、上流 (popcornmix/omxplayer) に報告

検証スクリプト・パッチ・資料:

* ``model_keyboard_input.py`` / ``model_keyboard_threads.py``
* ``model_vchiq_kernel.py`` / ``model_player_threads.py`` / ``model_subtitles.py``
* Python 3 の標準ライブラリだけで動きます
