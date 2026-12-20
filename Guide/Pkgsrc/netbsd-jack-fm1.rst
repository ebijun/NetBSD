========================================
NetBSD 上で JACK と M-VAVE FM-1 を動かす
========================================

:対象環境: NetBSD (``jackdmp 1.9.22`` / ``jack_umidi`` / ``jack-keyboard``)
:対象機材: M-VAVE FM-1 (USB MIDI 接続)
:確認済みデバイス例: ``/dev/rmidi1`` (MIDI チャンネル 1)

概要
====

NetBSD 上で JACK サーバー経由で M-VAVE FM-1 を演奏する手順と、音が出ないときの
切り分け方法をまとめる。基本構成は次の 3 要素からなる。

1. JACK サーバー (``jackd``)
2. Raw MIDI (``/dev/rmidiN``) と JACK MIDI を橋渡しする ``jack_umidi``
3. MIDI 送信クライアント (``jack-keyboard`` など)

1. デバイス番号の確認
======================

M-VAVE FM-1 を USB 接続した状態で、カーネルが割り当てた ``rmidi`` デバイスを確認する。

.. code-block:: sh

   dmesg | grep -E 'umidi|rmidi'

出力例 (``midi1 at umidi0`` の場合、デバイスファイルは ``/dev/rmidi1``):

.. code-block:: text

   umidi0 at uhub1 port 2 configuration 1 interface 1
   midi1 at umidi0: <0 >0 on umidi0

2. Raw MIDI 単体の疎通確認
==========================

JACK の設定に進む前に、``/dev/rmidi1`` へ直接バイト列を書き込んで FM-1 本体の
発音とデバイス番号を確認できる。競合を防ぐため、先に ``jack_umidi`` を止めておく。

.. code-block:: sh

   pkill -x jack_umidi

``echo`` は末尾に改行 (``0x0a``) が付くため、``printf`` の 8 進数表記で
Note On / Note Off を送信する。

.. code-block:: sh

   printf '\220\074\144' > /dev/rmidi1
   sleep 1
   printf '\200\074\000' > /dev/rmidi1

各バイトの意味は次のとおり。

.. list-table::
   :header-rows: 1
   :widths: 18 18 64

   * - 8 進数
     - 16 進数
     - 意味
   * - ``\220``
     - ``0x90``
     - チャンネル 1 の Note On
   * - ``\074``
     - ``0x3c``
     - ノート番号 60 (C4)
   * - ``\144``
     - ``0x64``
     - ベロシティ 100
   * - ``\200``
     - ``0x80``
     - チャンネル 1 の Note Off

ここで音が出れば、USB 接続・``/dev/rmidi1``・FM-1 本体の受信チャンネル 1 は正常である。

3. JACK サーバーと ``jack_umidi`` の起動
========================================

3.1 JACK サーバーを起動する
---------------------------

FM-1 本体のヘッドホン／ライン出力を直接聴く場合は、オーディオデバイスの競合を
避けるため ``dummy`` バックエンドで起動する。PC 側のオーディオ出力も使う場合は
``-d oss`` に切り替える。

.. code-block:: sh

   jackd -d dummy

.. note::

   ``'default' server already active`` と表示される場合は、すでに JACK サーバーが
   起動しているか、古いソケットが残っている。``pkill`` でプロセスを整理し、
   ``pgrep -fl jack`` で何も動いていないことを確認してから ``/tmp/jack-*`` を削除する。

   .. code-block:: sh

      pkill -x jack_umidi
      pkill -x jackd
      pkill -x jackdbus
      pgrep -fl jack
      rm -rf /tmp/jack-*

3.2 ``jack_umidi`` を入出力指定で起動する
-----------------------------------------

``jack_umidi`` の ``-C`` (capture) と ``-P`` (playback) は、どちらも引数に
``/dev/rmidiN`` のパスを必須で取る。多重起動するとデバイスを取り合うため、
既存プロセスを止めてから 1 つだけ起動する。

.. list-table::
   :header-rows: 1
   :widths: 28 72

   * - オプション
     - 役割
   * - ``-d /dev/rmidiN``
     - capture と playback の両方に同じデバイスを指定する
   * - ``-C /dev/rmidiN``
     - capture (FM-1 から PC への入力) デバイスを指定する
   * - ``-P /dev/rmidiN``
     - playback (PC から FM-1 への出力) デバイスを指定する
   * - ``-B``
     - バックグラウンドで実行する
   * - ``-S``
     - capture デバイス向けにチャンネルごとのサブデバイスを作成する
   * - ``-U <username>``
     - 指定したユーザーの JACK サーバーへ接続する
   * - ``-k``
     - デバイスが切断されたら終了する
   * - ``-n <name>``
     - ポート名を指定する (既定: ``jack_umidi``)
   * - ``-h``
     - ヘルプを表示する

出力のみ使う場合:

.. code-block:: sh

   pkill -x jack_umidi
   jack_umidi -P /dev/rmidi1 -B

入力と出力を分けて明示指定する場合 (別デバイス番号も指定可能):

.. code-block:: sh

   jack_umidi -C /dev/rmidi1 -P /dev/rmidi1 -B

4. ``jack-keyboard`` の起動と結線
=================================

``jack-keyboard`` の ``-C`` オプションで接続先ポートを直接指定すると、
``jack_lsp`` や ``jack_connect`` が入っていなくても 1 行で結線できる。

.. code-block:: sh

   jack-keyboard -C jack_umidi:midi.TX &

* ウィンドウ上部の ``Channel`` を ``1`` (FM-1 側と一致するチャンネル) に合わせる。
* 自動接続されない場合は、ウィンドウ上部の ``Output`` 欄で ``jack_umidi:midi.TX`` を選ぶ。
* ウィンドウをアクティブにして PC キーボード (``Z`` 〜 ``M`` など) を押すと発音する。

.. tip::

   ``jack_lsp`` や ``jack_connect`` を CLI で使いたい場合は、別パッケージの
   ``jack-example-tools`` をインストールする (``pkgin install jack-example-tools``)。

5. トラブルシューティング
=========================

``jack_umidi: option requires an argument -- P``
   ``-P`` (および ``-C``) の後ろに ``/dev/rmidi1`` のようなデバイスパスが必要である。

``jack_lsp: not found``
   ``jack_lsp`` / ``jack_connect`` はサーバー本体から ``jack-example-tools`` に分離されている。
   追加せずに結線する場合は ``jack-keyboard -C jack_umidi:midi.TX`` または ``qjackctl`` を使う。

``jack_umidi`` が複数起動して音が出ない
   ``ps auxww | grep jack`` で確認し、``pkill -x jack_umidi`` で掃除してから 1 プロセスだけ起動する。
