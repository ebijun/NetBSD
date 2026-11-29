#!/usr/bin/env python3
"""
モデルG: omxplayer の字幕スレッド (OMXPlayerSubtitles) の検証.

字幕スレッドは映像・音声と違い、メッセージパッシング (utils/Mailbox.h) で作られている。
描画用の状態 (subtitles, next_index, renderer など) は RenderLoop() のローカル変数で、
メインスレッドとは Mailbox (mutex + condition_variable) だけで通信する。

G-a: 共有変数のデータ競合 (ベクタクロック, mutex の unlock -> lock を同期辺とする)
G-b: 描画ループのロジック
     メインスレッドの操作が送るメッセージ列と、描画ループの反復 (時刻は非決定的。
     シークで戻ることもある) を組み合わせて探索し、次を検査する。
       G1 subtitles[next_index] を読むとき next_index < subtitles.size()
       G2 Reset() の upper_bound() の前提: subtitles が stop の昇順
     変種: 時刻 now が INT_MAX になりうる場合 (prev_now の番兵と衝突)
"""
import itertools, sys

INT_MAX = 2**31 - 1
INT_MIN = -2**31

# ------------------------------------------------------------------ G-a

def model_ga():
    """各スレッドの操作列 (OMXPlayerSubtitles.cpp を読んで抽出)。
    ('W'|'R', 変数) / ('lock', m) / ('unlock', m) / ('spawn',) / ('atomic', 変数)"""
    main = [
        ("W", "m_font_path"), ("W", "m_display"), ("W", "m_av_clock"),    # Open()
        ("atomic", "m_thread_stopped"),                                  # store(false)
        ("spawn",),                                                      # Create()
        ("atomic", "m_thread_stopped"),                                  # SendToRenderer: load
        ("lock", "mb"), ("W", "messages_"), ("unlock", "mb"),            # send(Flush)
        ("W", "m_subtitle_buffers"), ("W", "m_active_index"),            # AddPacket / SetActiveStream
        ("atomic", "m_thread_stopped"),
        ("lock", "mb"), ("W", "messages_"), ("unlock", "mb"),            # send(Push)
        ("join",),                                                       # Close(): StopThread
        ("W", "messages_"), ("W", "m_subtitle_buffers"),                 # m_mailbox.clear() 等
    ]
    render = [
        ("R", "m_font_path"), ("R", "m_display"), ("R", "m_av_clock"),   # Process() -> RenderLoop
        ("lock", "mb"), ("R", "messages_"), ("W", "messages_"), ("unlock", "mb"),   # receive
        ("lock", "mb"), ("R", "messages_"), ("W", "messages_"), ("unlock", "mb"),
        ("atomic", "m_thread_stopped"),                                  # store(true)
    ]
    progs = [main, render]
    races = {}
    n_paths = 0
    # 状態: pcs, vcs, lock の最後の解放 vc, 履歴
    init = ((0, 0), ((1, 0), (0, 0)), (), ())
    stack = [init]
    seen = set()
    while stack:
        st = stack.pop()
        if st in seen:
            continue
        seen.add(st)
        pcs, vcs, locks0, hist0 = st
        moved = False
        for t in (0, 1):
            locks = dict(locks0)      # スレッドごとにコピー (状態を共有しない)
            hist = hist0
            pc = pcs[t]
            if pc >= len(progs[t]):
                continue
            if t == 1 and pcs[0] <= 4:        # spawn 前は動けない
                continue
            op = progs[t][pc]
            vc = list(vcs[t])
            other = 1 - t
            if op[0] == "join" and pcs[1] < len(progs[1]):
                continue
            if op[0] == "lock":
                if locks.get(op[1], (None,))[0] is not None:
                    continue
                rel = locks.get(op[1], (None, (0, 0)))[1]
                vc = [max(a, b) for a, b in zip(vc, rel)]
                locks[op[1]] = (t, rel)
            elif op[0] == "unlock":
                locks[op[1]] = (None, tuple(vc))
            elif op[0] == "spawn":
                pass
            elif op[0] == "join":
                vc = [max(a, b) for a, b in zip(vc, vcs[1])]
            elif op[0] in ("R", "W"):
                for (tt, a, v, hvc) in hist:
                    if tt != t and v == op[1] and "W" in (a, op[0]):
                        if not all(x <= y for x, y in zip(hvc, vc)):
                            races.setdefault(op[1], True)
                hist = hist + ((t, op[0], op[1], tuple(vc)),)
            vc[t] += 1
            nvcs = list(vcs)
            nvcs[t] = tuple(vc)
            if op[0] == "spawn":
                nvcs[1] = tuple(max(a, b) for a, b in zip(nvcs[1], vc))
            npcs = list(pcs)
            npcs[t] += 1
            stack.append((tuple(npcs), tuple(nvcs), tuple(sorted(locks.items())), hist))
            moved = True
        if not moved:
            n_paths += 1
    return len(seen), races


# ------------------------------------------------------------------ G-b

EXTERNAL = ((0, 5), (10, 15))          # 外部字幕ファイル (ReadSrt の結果, stop 昇順)


class Viol(Exception):
    pass


def main_ops():
    ops = []
    for stream in (0, 1):
        for start, dur in ((0, 5), (10, 5), (3, 1)):
            ops.append(("AddPacket", stream, start, dur))
    ops += [("Flush",), ("SetUseExternal", True), ("SetUseExternal", False),
            ("SetVisible", True), ("SetVisible", False),
            ("SetActiveStream", 0), ("SetActiveStream", 1),
            ("SetDelay", 3), ("SetDelay", 0), ("DisplayText",)]
    return ops


def apply_main(m, op):
    """メインスレッド側 (OMXPlayerSubtitles のメソッド) を写したもの。送るメッセージを返す"""
    bufs, external, visible, active = m
    bufs = list(bufs)
    msgs = []

    def flush_renderer():
        if external:
            msgs.append(("Flush", EXTERNAL))
        else:
            msgs.append(("Flush", bufs[active]))

    k = op[0]
    if k == "AddPacket":
        _, s, start, dur = op
        stop = start + dur
        if bufs[s] and stop < bufs[s][-1][1]:
            stop = bufs[s][-1][1]
        bufs[s] = bufs[s] + ((start, stop),)
        if not external and visible and s == active:
            msgs.append(("Push", (start, stop)))
    elif k == "Flush":
        bufs = [(), ()]
        if visible:
            msgs.append(("Touch",) if external else ("Flush", ()))
    elif k == "SetUseExternal":
        external = op[1]
        if visible:
            flush_renderer()
    elif k == "SetVisible":
        if op[1] and not visible:
            visible = True
            flush_renderer()
        elif not op[1] and visible:
            visible = False
            msgs.append(("Flush", ()))
    elif k == "SetActiveStream":
        active = op[1]
        if not external and visible:
            flush_renderer()
    elif k == "SetDelay":
        msgs.append(("SetDelay", op[1]))
    elif k == "DisplayText":
        msgs.append(("DisplayText",))
    return (tuple(bufs), external, visible, active), msgs


def render_iter(r, queue, t_top, t_now, osd_expired, fixed=False):
    """RenderLoop の for(;;) 1 回分を写したもの"""
    subs, prev_now, next_index, paused, have_next, current_stop, showing, osd, delay, need_reset = r
    subs = list(subs)

    def at(i, where):
        if not (0 <= i < len(subs)):
            raise Viol("G1: subtitles[%d] の範囲外アクセス (size=%d, %s)" % (i, len(subs), where))
        return subs[i]

    # ループ先頭: タイムアウトの計算
    if not paused:
        now = t_top - delay
        if have_next:
            at(next_index, "till_next_start")
    # receive_wait: 届いているメッセージをすべて処理
    for msg in queue:
        k = msg[0]
        if k == "Push":
            subs.append(msg[1])
        elif k == "Flush":
            subs = list(msg[1])
            if fixed: need_reset = True
            else: prev_now = INT_MAX
        elif k == "SetDelay":
            delay = msg[1]
            if fixed: need_reset = True
            else: prev_now = INT_MAX
        elif k == "DisplayText":
            showing = True; osd = True
            if fixed: need_reset = True
            else: prev_now = INT_MAX
    now = t_now - delay if t_now != INT_MAX else INT_MAX

    def try_prepare():
        nonlocal next_index, have_next
        while next_index != len(subs):
            if at(next_index, "TryPrepare")[1] > now:
                have_next = True
                break
            next_index += 1

    def reset():
        nonlocal next_index, have_next, current_stop
        current_stop = INT_MIN
        stops = [s[1] for s in subs]
        if stops != sorted(stops):
            raise Viol("G2: Reset() の upper_bound に stop 順でない subtitles を渡した %s" % (subs,))
        next_index = next((i for i, s in enumerate(subs) if now < s[1]), len(subs))
        have_next = next_index != len(subs)

    if need_reset or now < prev_now or (have_next and at(next_index, "stale 判定")[1] <= now):
        reset()
        need_reset = False
    elif not have_next:
        try_prepare()
    prev_now = now
    if osd and osd_expired:
        osd = False
    if not osd and current_stop <= now:
        if have_next and at(next_index, "show 判定")[0] <= now:
            showing = True
            current_stop = subs[next_index][1]
            next_index += 1
            have_next = False
            try_prepare()
        elif showing:
            showing = False
    return (tuple(subs), prev_now, next_index, paused, have_next, current_stop, showing, osd, delay, need_reset)


def model_gb(times, depth, fixed=False):
    m0 = (((), ()), True, True, 0)
    r0 = (EXTERNAL, 0, 0, False, False, INT_MIN, False, False, 0, False)   # Open() の Flush(external) 処理後
    viol = {}
    seen = set()
    n = 0
    stack = [(m0, r0, (), depth, ())]
    ops = main_ops()
    while stack:
        m, r, q, d, tr = stack.pop()
        key = (m, r, q, d)
        if key in seen:
            continue
        seen.add(key)
        n += 1
        if d == 0:
            continue
        for op in ops:
            nm, msgs = apply_main(m, op)
            stack.append((nm, r, q + tuple(msgs), d - 1, tr + ("main:%s" % (op,),)))
        for t1, t2, oe in itertools.product(times, times, (False, True)):
            try:
                nr = render_iter(r, q, t1, t2, oe, fixed)
            except Viol as e:
                viol.setdefault(str(e).split(" (")[0] if "G2" in str(e) else str(e),
                                tr + ("render: 時刻 %s -> %s で反復" % (t1, t2),))
                continue
            stack.append((m, nr, (), d - 1, tr + ("render(t=%s,%s)" % (t1, t2),)))
    return n, viol


def show(title, n, viol, unit="状態"):
    print("== %s: %d %s" % (title, n, unit))
    if not viol:
        print("   違反なし")
    for v, tr in sorted(viol.items()):
        print("   違反: " + v)
        if tr is not True:
            print("      反例: " + " -> ".join(tr))


if __name__ == "__main__":
    print("#### G-a: メインスレッドと字幕スレッドのデータ競合")
    n, races = model_ga()
    show("Mailbox 経由の通信", n, {("データ競合: " + k): True for k in races})
    print("#### G-b: 描画ループのロジック")
    n, viol = model_gb((0, 4, 12, 20), 5)
    show("時刻 0..20 (シークで戻る場合を含む), 5 手", n, viol)
    n, viol = model_gb((0, 12, INT_MAX), 4)
    show("時刻に INT_MAX を含めた場合, 4 手", n, viol)
    n, viol = model_gb((0, 4, 12, 20), 5, fixed=True)
    show("修正版 (番兵の代わりに need_reset), 時刻 0..20, 5 手", n, viol)
    n, viol = model_gb((0, 12, INT_MAX), 4, fixed=True)
    show("修正版, 時刻に INT_MAX を含めた場合, 4 手", n, viol)
