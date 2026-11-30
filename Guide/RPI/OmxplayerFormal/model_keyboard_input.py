#!/usr/bin/env python3
"""
モデルA: Keyboard::Process() の1反復（pkgsrc パッチ適用後）の有界モデル検査.

環境（OS / libc）の振る舞いを非決定的選択として全列挙し、各経路で
安全性性質を検査する。値は抽象化し「初期化済みか否か」と「インデックス範囲」を追跡する。

環境の非決定性 (POSIX / NetBSD の仕様に基づく):
  select():  timeout(0)       -> fds はクリアされる
             ready(1)         -> fds に STDIN が残る
             error(-1, EINTR) -> POSIX: 失敗時 fds は「変更されない」 => STDIN ビットが残る
  ioctl(FIONREAD): 成功で nb = 0..N, 失敗(-1) で nb は書かれない(未初期化のまま)
       nb = 0 は「stdin が EOF」(/dev/null, 閉じたパイプ, 端末ハングアップ) で現実に起きる
  getchar(): 文字 or EOF

検査する性質:
  P1: 未初期化変数 (ch[i], nb) を読まない
  P2: 配列添字が範囲内
  P3: 入力が無い反復で m_keymap に要素が挿入されない (std::map::operator[] は挿入する)
  P4: 入力が無い反復でアクションを送らない (ゴミ値による誤操作の防止)
"""
import itertools, sys

N_MAX_FIONREAD = 10   # 8 を超える値も含めて境界を検査

SELECT = ["timeout", "ready", "error_eintr"]
FIONREAD = ["fail"] + list(range(0, N_MAX_FIONREAD + 1))


class Violation(Exception):
    pass


def run_original(sel, fion, getchar_results):
    """パッチ適用後の現行コードを忠実に写したもの"""
    trace = []
    ch = [None] * 8          # None = 未初期化
    nb = None
    inserted = False
    sent = False
    viol = []

    # Hit(): select の戻り値を見ずに FD_ISSET だけ返す
    if sel == "timeout":
        hit = False
    else:                    # ready / error(fds 未変更)
        hit = True
    if not hit:
        return viol, trace
    # ioctl(STDIN_FILENO, FIONREAD, &nb);  戻り値未検査
    if fion != "fail":
        nb = fion
    # for (chnum = 0; chnum < nb && chnum < 8; chnum++) ch[chnum] = getchar();
    chnum = 0
    gi = iter(getchar_results)
    while True:
        if nb is None:
            viol.append("P1: 未初期化の nb を読んだ (ioctl 失敗)")
            break   # 未定義動作: 以降は保守的に打ち切り
        if not (chnum < nb and chnum < 8):
            break
        if not (0 <= chnum < 8):
            viol.append("P2: ch[%d] 範囲外書き込み" % chnum)
        ch[chnum] = next(gi, "EOF")
        chnum += 1
    if nb is None:
        return viol, trace
    # if (chnum > 1) ch[0] = ch[chnum-1] | (ch[chnum-2] << 8);
    if chnum > 1:
        for i in (chnum - 1, chnum - 2):
            if ch[i] is None:
                viol.append("P1: 未初期化 ch[%d]" % i)
        ch[0] = "combined"
    # if (m_keymap[ch[0]] != 0) send_action(...)
    if ch[0] is None:
        viol.append("P1: 未初期化の ch[0] を m_keymap の添字に使用")
    if chnum == 0:
        inserted = True           # operator[] は未登録キーを挿入しうる
        viol.append("P3: 入力なしで m_keymap[ゴミ値] が要素を挿入しうる")
        viol.append("P4: 入力なしでゴミ値(=前回のキーの残骸など)に対応するアクションを送りうる")
    return viol, trace


def run_fixed(sel, fion, getchar_results):
    """修正版 (fix/patch-Keyboard.cpp と同じロジック)"""
    viol = []
    ch = [None] * 8
    # Hit(): select の戻り値 > 0 のときだけ真
    if sel != "ready":
        return viol, []
    if fion == "fail":
        return viol, []           # ioctl 失敗 -> nb を使わない
    nb = fion
    if nb <= 0:
        # EOF: 入力源が無くなった -> スレッドは読み取りを止める (busy loop 回避)
        return viol, ["stop-reading"]
    chnum = 0
    gi = iter(getchar_results)
    while chnum < nb and chnum < 8:
        c = next(gi, "EOF")
        if c == "EOF":
            break
        ch[chnum] = c
        chnum += 1
    if chnum == 0:
        return viol, []
    if chnum > 1:
        for i in (chnum - 1, chnum - 2):
            if ch[i] is None:
                viol.append("P1: 未初期化 ch[%d]" % i)
        ch[0] = "combined"
    if ch[0] is None:
        viol.append("P1: 未初期化 ch[0]")
    # m_keymap.find() を使い挿入しない -> P3 は構造的に満たす
    return viol, []


def explore(fn):
    found = {}
    n = 0
    for sel in SELECT:
        for fion in FIONREAD:
            k = 0 if fion == "fail" else min(fion, 8)
            for g in itertools.product(["c", "EOF"], repeat=k):
                n += 1
                viol, _ = fn(sel, fion, g)
                for v in viol:
                    found.setdefault(v, (sel, fion, g))
    return n, found


if __name__ == "__main__":
    for name, fn in (("現行コード", run_original), ("修正版", run_fixed)):
        n, found = explore(fn)
        print("== %s: %d 経路を網羅探索" % (name, n))
        if not found:
            print("   違反なし (P1-P4 すべて成立)")
        for v, (sel, fion, g) in sorted(found.items()):
            print("   違反: %s" % v)
            print("      反例: select=%s, FIONREAD=%s, getchar=%s" % (sel, fion, list(g)))
