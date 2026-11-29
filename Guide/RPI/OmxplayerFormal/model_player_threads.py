#!/usr/bin/env python3
"""
モデルE/F: omxplayer の映像・音声スレッド (OMXPlayerVideo / OMXPlayerAudio) の検証.

小さなスレッド・インタプリタ:
  各スレッドは命令列。命令は (状態, スレッド番号) を受け取り、
  実行可能なら [(新しい状態, ラベル), ...] を返す (複数なら非決定的選択)。
  mutex / 条件変数 (spurious wakeup あり) / join を備え、全インターリーブを探索する。

モデルE: パケットキューと Flush (シーク) のプロトコル
  対象: OMXPlayer{Video,Audio}::Process / AddPacket / Flush / Close, OMXPlayerVideo::Reset
  性質:
    E1 デッドロックしない
    E2 シーク後に追加したパケットはちょうど1回デコードされる (取りこぼしなし)
    E3 シーク前のパケットは Flush 完了後にデコードされない (古いデータを流さない)
    E4 全パケットがちょうど1回解放される (リーク・二重解放なし)

モデルF: 音声デコーダ (m_decoder / m_pAudioCodec) の寿命
  対象: OMXPlayerAudio::Decode の形式変更処理 (CloseDecoder/OpenDecoder),
        メインスレッドの GetCacheTotal()/GetDelay() (if(m_decoder) return m_decoder->...),
        Decode が false を返したときの再試行
  性質:
    F1 解放済みのオブジェクトを使わない (use-after-free)
    F2 NULL を参照しない
"""
import sys

# ---------------------------------------------------------------- engine

def freeze(d):
    return tuple(sorted((k, freeze(v) if isinstance(v, dict) else v) for k, v in d.items()))


class Prog:
    def __init__(self):
        self.ins = []
        self.labels = {}

    def label(self, name):
        self.labels[name] = len(self.ins)

    def add(self, fn):
        self.ins.append(fn)


def explore(progs, init_shared, check_end, max_states=2_000_000):
    """progs: list of Prog. 状態 = (shared, pcs, waiting) """
    n = len(progs)
    init = (freeze(init_shared), tuple(0 for _ in progs), tuple(False for _ in progs))
    seen = set()
    stack = [(init, ())]
    viol = {}
    while stack:
        st, tr = stack.pop()
        if st in seen:
            continue
        seen.add(st)
        if len(seen) > max_states:
            raise RuntimeError("state explosion")
        shared_t, pcs, waiting = st
        sh = dict(shared_t)
        if "_crash" in sh:
            viol.setdefault(sh["_crash"], tr)
            continue
        succ = []
        for t in range(n):
            pc = pcs[t]
            if pc >= len(progs[t].ins):
                continue
            if waiting[t]:
                # spurious wakeup も許す (pthread_cond_wait の仕様)
                nw = waiting[:t] + (False,) + waiting[t + 1:]
                succ.append(((shared_t, pcs, nw), "T%d: spurious wakeup" % t))
                continue
            for res in progs[t].ins[pc](dict(sh), t, progs[t].labels, dict(zip(range(n), waiting))):
                nsh, npc, label, wake_all, wait_me = res
                nw = list(waiting)
                if wake_all is not None:
                    for i in range(n):
                        if nw[i] and wake_all == "all":
                            nw[i] = False
                if wait_me:
                    nw[t] = True
                npcs = pcs[:t] + (npc if npc is not None else pc + 1,) + pcs[t + 1:]
                succ.append(((freeze(nsh), npcs, tuple(nw)), "T%d: %s" % (t, label)))
        if not succ:
            done = all(pcs[t] >= len(progs[t].ins) for t in range(n))
            if not done:
                viol.setdefault("E1/F: デッドロック (pc=%s)" % (pcs,), tr)
            else:
                for v in check_end(sh):
                    viol.setdefault(v, tr)
            continue
        for s, l in succ:
            stack.append((s, tr + (l,)))
    return len(seen), viol


# 命令ヘルパ: 戻り値は [(shared, next_pc or None, label, wake, wait_me)]
def lock(m):
    def f(sh, t, L, W):
        if sh[m] is None:
            sh[m] = t
            return [(sh, None, "lock(%s)" % m, None, False)]
        return []
    return f


def unlock(m):
    def f(sh, t, L, W):
        assert sh[m] == t, (m, sh[m], t)
        sh[m] = None
        return [(sh, None, "unlock(%s)" % m, None, False)]
    return f


def cond_wait_if(pred, m, desc):
    """if (pred) pthread_cond_wait(cond, m);  2 命令に展開: 待ちに入る / 起きたら m を取り直す"""
    def enter(sh, t, L, W):
        if pred(sh, t):
            sh[m] = None
            return [(sh, None, "cond_wait 開始 (%s)" % desc, None, True)]
        return [(sh, L["_after_wait_%d" % id(enter)], "cond_wait せず (%s)" % desc, None, False)]
    def reacquire(sh, t, L, W):
        if sh[m] is None:
            sh[m] = t
            return [(sh, None, "起床して lock(%s)" % m, None, False)]
        return []
    return enter, reacquire


def broadcast():
    def f(sh, t, L, W):
        return [(sh, None, "cond_broadcast", "all", False)]
    return f


def do(fn, label):
    def f(sh, t, L, W):
        r = fn(sh, t)
        if r is None:
            r = sh
        return [(r, None, label, None, False)]
    return f


def branch(pred, target, label):
    def f(sh, t, L, W):
        if pred(sh, t):
            return [(sh, L[target], label + " -> " + target, None, False)]
        return [(sh, None, label + " -> 次へ", None, False)]
    return f


def await_(pred, label):
    def f(sh, t, L, W):
        if pred(sh, t):
            return [(sh, None, label, None, False)]
        return []
    return f


def choice(options):
    """options: [(fn(sh,t)->sh, label)]  非決定的選択"""
    def f(sh, t, L, W):
        outs = []
        for fn, label in options:
            c = dict(sh)
            r = fn(c, t)
            outs.append((r if r is not None else c, None, label, None, False))
        return outs
    return f


# ---------------------------------------------------------------- model E

def model_e(kind, fixed):
    """kind: 'video' (シーク後に Reset() あり) / 'audio' (Reset なし)"""
    sh = dict(m=None, d=None, queue=(), flush=False, flush_req=False, abort=False, stop=False,
              wpkt=0, decoded=(), freed=(), flushed_at=-1, events=(), done=False)
    # パケット 1,2 はシーク前, 3,4 はシーク後
    def ev(sh, e):
        sh["events"] = sh["events"] + (e,)

    def add_packet(p):
        def push(sh, t):
            sh["queue"] = sh["queue"] + (p,)
        return [lock("m"), do(push, "AddPacket(%d)" % p), unlock("m"), broadcast()]

    def free(sh, p):
        sh["freed"] = sh["freed"] + (p,)

    def flush_seq(tag):
        def set_req(sh, t):
            sh["flush_req"] = True
        def body(sh, t):
            sh["flush_req"] = False
            sh["flush"] = True
            for p in sh["queue"]:
                free(sh, p)
            sh["queue"] = ()
        def mark(sh, t):
            ev(sh, "flushed")
        return [do(set_req, "Flush: m_flush_requested=true"), lock("m"), lock("d"),
                do(body, "Flush: m_flush=true, キューを解放"), unlock("d"), unlock("m"),
                do(mark, "Flush 完了")]

    main = Prog()
    for ins in add_packet(1) + add_packet(2) + flush_seq("seek"):
        main.add(ins)
    if kind == "video" and not fixed:
        def reset(sh, t):
            sh["flush"] = False      # Reset(): ロックなしで m_flush = false
        main.add(do(reset, "Reset: m_flush=false (ロックなし)"))
    for ins in add_packet(3) + add_packet(4):
        main.add(ins)
    # EOF 待ち: キューが空でスレッドがパケットを持っていない
    main.add(await_(lambda s, t: not s["queue"] and s["wpkt"] == 0, "EOF 待ち完了"))
    # Close()
    main.add(do(lambda s, t: s.update(abort=True), "Close: m_bAbort=true"))
    for ins in flush_seq("close"):
        main.add(ins)
    main.add(lock("m")); main.add(broadcast()); main.add(unlock("m"))
    main.add(do(lambda s, t: s.update(stop=True), "StopThread: m_bStop=true"))
    main.add(await_(lambda s, t: s["done"], "pthread_join"))

    w = Prog()
    w.label("L0")
    w.add(lock("m"))
    enter, reacq = cond_wait_if(lambda s, t: not (s["stop"] or s["abort"]) and not s["queue"], "m", "キュー空")
    w.add(enter); w.add(reacq)
    w.label("_after_wait_%d" % id(enter))
    w.add(branch(lambda s, t: s["stop"] or s["abort"], "EXIT_UNLOCK", "m_bStop||m_bAbort ?"))

    def first_block(sh, t, L, W):
        if sh["flush"] and sh["wpkt"]:
            p = sh["wpkt"]
            free(sh, p); sh["wpkt"] = 0; sh["flush"] = False
            return [(sh, None, "flush で破棄 pkt%d" % p, None, False)]
        elif not sh["wpkt"] and sh["queue"]:
            sh["wpkt"] = sh["queue"][0]; sh["queue"] = sh["queue"][1:]
            if fixed:
                sh["flush"] = False   # 修正: Flush 後に取り出したパケットは新しいもの
            return [(sh, None, "pop pkt%d%s" % (sh["wpkt"], " (m_flush=%s)" % sh["flush"]), None, False)]
        return [(sh, None, "pop なし", None, False)]
    w.add(first_block)
    w.add(unlock("m"))
    w.add(lock("d"))

    def second_block(sh, t):
        p = sh["wpkt"]
        if sh["flush"] and p:
            free(sh, p); sh["wpkt"] = 0; sh["flush"] = False
            return [(sh, "flush で破棄 pkt%d" % p)]
        elif p:
            outs = []
            s1 = dict(sh)
            s1["decoded"] = s1["decoded"] + ((p, len(s1["events"])),)
            s1["events"] = s1["events"] + (("dec", p),)
            free(s1, p); s1["wpkt"] = 0
            outs.append((s1, "Decode(pkt%d)" % p))
            if sh["flush_req"]:
                s2 = dict(sh); free(s2, p); s2["wpkt"] = 0
                outs.append((s2, "Decode: m_flush_requested で中断 pkt%d" % p))
            return outs
        return [(sh, "パケットなし")]

    def second(sh, t, L, W):
        return [(s, None, lab, None, False) for s, lab in second_block(sh, t)]
    w.add(second)
    w.add(unlock("d"))
    w.add(branch(lambda s, t: True, "L0", "ループ"))
    w.label("EXIT_UNLOCK")
    w.add(unlock("m"))

    def fin(sh, t):
        if sh["wpkt"]:
            free(sh, sh["wpkt"]); sh["wpkt"] = 0
        sh["done"] = True
    w.add(do(fin, "スレッド終了"))

    def check_end(sh):
        v = []
        freed = sh["freed"]
        for p in (1, 2, 3, 4):
            c = freed.count(p)
            if c != 1:
                v.append("E4: pkt%d の解放回数 %d" % (p, c))
        decs = [p for p, _ in sh["decoded"]]
        for p in (3, 4):
            if decs.count(p) != 1:
                v.append("E2: シーク後の pkt%d がデコードされない (%d 回)" % (p, decs.count(p)))
        evs = sh["events"]
        if "flushed" in evs:
            k = evs.index("flushed")
            for e in evs[k:]:
                if isinstance(e, tuple) and e[1] in (1, 2):
                    v.append("E3: シーク前の pkt%d が Flush 後にデコードされた" % e[1])
        return v

    return explore([main, w], sh, check_end)


# ---------------------------------------------------------------- model F

def model_f(fixed):
    # dec / codec: オブジェクト番号 (0 = NULL)。alive: 生きているオブジェクト
    sh = dict(dl=None, dec=1, codec=1, alive=(1,), next=2, err=False, nq=2, exit=False, done=False, tmp=0, old=0, tmpdec=0)

    def crash(sh, msg):
        sh["_crash"] = msg
        return sh

    # 音声スレッド: 形式変更を含むパケットを 1 つ処理し、続くパケット (キューにある) を処理する
    a = Prog()
    if fixed:
        # パッチどおり: ポインタを外すときだけロック, delete はロックの外
        a.add(lock("dl"))
        a.add(do(lambda s, t: s.update(old=s["dec"], dec=0), "CloseDecoder: lock 下で m_decoder=NULL"))
        a.add(unlock("dl"))
        a.add(do(lambda s, t: s.update(alive=tuple(x for x in s["alive"] if x != s["old"])),
                 "CloseDecoder: delete (ロックの外)"))
    else:
        a.add(do(lambda s, t: s.update(alive=tuple(x for x in s["alive"] if x != s["dec"]), dec=0),
                 "CloseDecoder: delete m_decoder; m_decoder=NULL"))
    a.add(do(lambda s, t: s.update(alive=tuple(x for x in s["alive"] if x != s["codec"]), codec=0),
             "CloseAudioCodec"))

    def new_obj(s, field):
        s[field] = s["next"]; s["alive"] = s["alive"] + (s["next"],); s["next"] += 1

    a.add(choice([(lambda s, t: (new_obj(s, "codec"), s)[1], "OpenAudioCodec 成功"),
                  (lambda s, t: s.update(err=True), "OpenAudioCodec 失敗 -> m_player_error=false")]))
    a.add(branch(lambda s, t: s["err"], "FAILED", "失敗?"))
    if fixed:
        # 初期化を済ませたローカル変数を, ロック下で公開する
        a.add(choice([(lambda s, t: (new_obj(s, "tmpdec"), s)[1], "OpenDecoder: ローカルに作成・初期化 成功"),
                      (lambda s, t: s.update(err=True), "OpenDecoder 失敗 -> m_player_error=false")]))
        a.add(branch(lambda s, t: s["err"], "FAILED", "失敗?"))
        a.add(lock("dl"))
        a.add(do(lambda s, t: s.update(dec=s["tmpdec"]), "OpenDecoder: lock 下で m_decoder を公開"))
        a.add(unlock("dl"))
    else:
        a.add(choice([(lambda s, t: (new_obj(s, "dec"), s)[1], "OpenDecoder 成功"),
                      (lambda s, t: s.update(err=True), "OpenDecoder 失敗 -> Decode は false")]))
        a.add(branch(lambda s, t: s["err"], "FAILED", "失敗?"))
    a.add(branch(lambda s, t: True, "END", "Decode 成功"))
    a.label("FAILED")
    if fixed:
        # 修正: エラー状態ではパケットを捨てて (true を返して) デコーダに触らない
        a.add(do(lambda s, t: None, "Decode: m_player_error なのでパケットを破棄"))
        a.add(branch(lambda s, t: True, "END", "終了"))
    else:
        # Decode が false -> Process はパケットを持ったまま。キューが空でないので即座に再試行
        def retry(s, t):
            if s["exit"]:
                return s
            if s["codec"] == 0:
                return crash(s, "F2: 再試行の Decode で m_pAudioCodec (NULL) を参照")
            if s["dec"] == 0:
                return crash(s, "F2: 再試行の Decode で m_decoder (NULL) を参照")
            return s
        a.add(retry_guard := do(retry, "Process: 同じパケットで Decode を再試行"))
    a.label("END")
    a.add(do(lambda s, t: s.update(done=True), "音声スレッド 区切り"))

    # メインスレッド: Error() を確認してから GetCacheTotal() を 2 回呼ぶ
    m = Prog()
    for i in range(2):
        m.add(branch(lambda s, t: s["err"], "EXIT", "Error()?"))
        if fixed:
            m.add(lock("dl"))
            def use_locked(s, t):
                if s["dec"] and s["dec"] not in s["alive"]:
                    return crash(s, "F1: 解放済み m_decoder を使用")
                return s
            m.add(do(use_locked, "GetCacheTotal(): lock 下で if(m_decoder) 使用"))
            m.add(unlock("dl"))
        else:
            m.add(do(lambda s, t: s.update(tmp=1 if s["dec"] else 0), "GetCacheTotal: if (m_decoder)"))
            m.add(branch(lambda s, t: not s["tmp"], "SKIP%d" % i, "NULL なら 0 を返す"))
            m.add(do(lambda s, t: s.update(tmp=s["dec"]), "m_decoder を再読み込み"))
            def use(s, t):
                if s["tmp"] == 0:
                    return crash(s, "F2: if(m_decoder) の後に NULL になった m_decoder を参照")
                if s["tmp"] not in s["alive"]:
                    return crash(s, "F1: 解放済みの m_decoder->GetCacheTotal() を呼んだ (use-after-free)")
                return s
            m.add(do(use, "m_decoder->GetCacheTotal()"))
            m.label("SKIP%d" % i)
    m.add(branch(lambda s, t: True, "END", ""))
    m.label("EXIT")
    m.add(do(lambda s, t: s.update(exit=True), "audio player error -> do_exit"))
    m.label("END")
    m.add(do(lambda s, t: None, "メイン 区切り"))

    return explore([m, a], sh, lambda s: [])


def show(title, n, viol):
    print("== %s: %d 状態" % (title, n))
    if not viol:
        print("   違反なし")
    for v, tr in sorted(viol.items()):
        print("   違反: " + v)
        # 長いトレースは要点だけ: spurious wakeup とロック操作を省く
        keys = ("AddPacket", "Flush", "Reset", "Decode", "破棄", "pop pkt", "Close", "delete",
                "Open", "GetCacheTotal", "m_decoder", "Error", "再試行", "error")
        steps = [x for x in tr if any(k in x for k in keys) and "spurious" not in x]
        print("      反例 (%d 手): " % len(steps) + " -> ".join(steps))


if __name__ == "__main__":
    print("#### モデルE: パケットキューと Flush (シーク)")
    for kind in ("video", "audio"):
        for fixed in (False, True):
            n, viol = model_e(kind, fixed)
            show("%s %s" % ("OMXPlayerVideo" if kind == "video" else "OMXPlayerAudio",
                            "修正版" if fixed else "現行"), n, viol)
    print("#### モデルF: 音声デコーダの寿命 (形式変更)")
    for fixed in (False, True):
        n, viol = model_f(fixed)
        show("OMXPlayerAudio %s" % ("修正版" if fixed else "現行"), n, viol)
