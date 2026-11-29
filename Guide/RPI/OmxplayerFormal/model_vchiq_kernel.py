#!/usr/bin/env python3
"""
モデルC/D: userland (libvchiq_arm) と NetBSD カーネル vchiq ドライバ間の ioctl 契約の検証.

根拠となるコード:
  NetBSD sys/kern/sys_generic.c:680
      if (error == 0 && (com&IOC_OUT) && size) copyout(...)
      => ioctl がエラーを返すと, ドライバが pargs に書いた値はユーザに届かない
         (Linux 版ドライバは put_user/copy_to_user で直接書くので届く)
  sys/external/bsd/vchiq/dist/interface/vchiq_arm/vchiq_arm.c
      QUEUE_BULK_* : BLOCKING で転送をキューした後にシグナル -> waiter を
                     bulk_waiter_list に p_pid をキーとして保存, pargs->mode = WAITING, -EINTR
                     WAITING : p_pid が一致する waiter を探して待ち直す. 無ければ -ESRCH
      AWAIT_COMPLETION : pargs->count / pargs->msgbufcount を成功時のみ返す
  vchiq_core.c vchiq_bulk_transfer: キュー投入前の割り込みは全て取り消し後に RETRY
  userland vchiq_lib.c: RETRY(r,x) は EINTR の間 同じ args で ioctl を再発行
  omxplayer.cpp:479 blank_background() -> vc_dispmanx_resource_write_data
      -> VCHI_FLAGS_BLOCK_UNTIL_DATA_READ -> VCHIQ_BULK_MODE_BLOCKING (起動時に必ず通る)

モデルC 性質:
  C1 各要求につきバルク転送はちょうど1回キューされる (重複なし)
  C2 ioctl が成功で戻るのは, その要求自身の転送が完了した後 (DMA 中のバッファを返さない)
  C3 デッドロックしない (全スレッドが最終的に戻る)
  C4 bulk_waiter がリークしない
"""
import sys

VARIANTS = {
    #               key       copyout_on_error  auto_resume
    "Linux 版ドライバ (参考)":            ("tid", True,  False),
    "NetBSD 現行":                        ("pid", False, False),
    "NetBSD + copyout だけ直した場合":    ("pid", True,  False),
    "NetBSD 修正案 (lwp キー+自動再開)":   ("lid", False, True),
}


def model_c(key_kind, copyout, auto_resume, nthreads, max_sigs):
    def key(t):
        return 0 if key_kind == "pid" else t

    # state:
    #  th: tuple per thread (status, umode, waiting_bulk)  status: idle/wait/ok/err
    #  bulks: tuple of (req, completed)
    #  wl: tuple of (key, bulk_idx)  (bulk_waiter_list, 先頭から検索)
    #  served: frozenset of reqs the VideoCore side already consumed
    init = (tuple(("idle", "B", None) for _ in range(nthreads)), (), (), frozenset(), max_sigs)
    seen = set()
    stack = [(init, ())]
    viol = {}

    def report(name, tr):
        viol.setdefault(name, tr)

    while stack:
        st, tr = stack.pop()
        if st in seen:
            continue
        seen.add(st)
        th, bulks, wl, served, sigs = st
        succ = []
        for t, (status, um, wb) in enumerate(th):
            def setth(new):
                return th[:t] + (new,) + th[t + 1:]
            if status == "idle":
                found = [i for i, (k, b) in enumerate(wl) if k == key(t)]
                if um == "W" or (auto_resume and found):
                    if not found:
                        succ.append(((setth(("err", um, None)), bulks, wl, served, sigs), "T%d:ioctl(WAITING)->ESRCH" % t))
                    else:
                        i = found[0]
                        b = wl[i][1]
                        nwl = wl[:i] + wl[i + 1:]
                        succ.append(((setth(("wait", um, b)), bulks, nwl, served, sigs), "T%d:ioctl(%s) resume waiter(bulk%d)" % (t, um, b)))
                else:
                    if sigs > 0:
                        succ.append(((th, bulks, wl, served, sigs - 1), "T%d:ioctl(BLOCKING) キュー前にシグナル->EINTR->RETRY" % t))
                    nb = bulks + ((t, False),)
                    succ.append(((setth(("wait", um, len(bulks))), nb, wl, served, sigs), "T%d:ioctl(BLOCKING) bulk%d をキュー" % (t, len(bulks))))
            elif status == "wait":
                if bulks[wb][1]:
                    # C2: 自分の転送か?
                    if bulks[wb][0] != t:
                        report("C2: 他スレッドの転送完了で戻った (自分のバッファは DMA 中のまま)", tr + ("T%d: bulk%d(T%d の転送)の完了で成功復帰" % (t, wb, bulks[wb][0]),))
                    succ.append(((setth(("ok", um, None)), bulks, wl, served, sigs), "T%d:成功で復帰" % t))
                elif sigs > 0:
                    nwl = wl + ((key(t), wb),)
                    num = "W" if copyout else um
                    succ.append(((setth(("idle", num, None)), bulks, nwl, served, sigs - 1),
                                 "T%d:転送待ち中にシグナル->waiter 保存, pargs->mode=WAITING, EINTR (%s)" % (t, "ユーザに反映" if copyout else "copyout されず mode=BLOCKING のまま")))
        # VideoCore: 各要求につき最初にキューされた転送だけを読む
        for i, (r, done) in enumerate(bulks):
            if not done and r not in served:
                if all(not (rr == r and j < i) for j, (rr, _) in enumerate(bulks)):
                    nb = bulks[:i] + ((r, True),) + bulks[i + 1:]
                    succ.append(((th, nb, wl, served | {r}, sigs), "VC: bulk%d(T%d) を転送完了" % (i, r)))
        if not succ:
            # 終端状態の検査
            for r in range(nthreads):
                c = sum(1 for (rr, _) in bulks if rr == r)
                if c > 1:
                    report("C1: 同一要求の転送が %d 回キューされた (重複転送)" % c, tr)
            if any(s == "wait" for s, _, _ in th):
                report("C3: デッドロック (完了しない重複転送をスレッドが永久に待つ)", tr)
            if any(s == "err" for s, _, _ in th):
                report("C3': 要求が ESRCH で失敗", tr)
            if wl:
                report("C4: bulk_waiter がリーク", tr)
            continue
        for ns, label in succ:
            stack.append((ns, tr + (label,)))
    return len(seen), viol


def model_d(max_completions, max_sigs):
    """
    モデルD: AWAIT_COMPLETION (completion_thread) の契約.
    カーネルは completion を最大 args.count 件, ヘッダ付きは msgbuf を末尾から消費.
    NetBSD では count/msgbufcount は成功時のみユーザに返る.
    性質: D1 全 completion がちょうど1回配送, D2 msgbuf 会計が一致 (二重使用/リークなし),
          D3 closing でない限り completion_thread は終了しない
    """
    viol = {}
    # 生成する completion 列: 各要素 header有無
    import itertools
    n_paths = 0
    for n in range(0, max_completions + 1):
        for hdrs in itertools.product([False, True], repeat=n):
            for sig_pattern in itertools.product([False, True], repeat=max_sigs):
                for closing in (False, True):
                    n_paths += 1
                    ring = list(hdrs)
                    delivered = []
                    user_bufs = list(range(8))        # userland が渡した msgbuf
                    kernel_used = []                  # カーネルが書き込んだ msgbuf
                    next_buf = 8
                    sig = list(sig_pattern)
                    thread_exit_reason = None
                    for _ in range(20):
                        # refill (userland)
                        while len(user_bufs) < 8:
                            user_bufs.append(next_buf); next_buf += 1
                        # ioctl
                        if not ring and not closing:
                            if sig:
                                s = sig.pop(0)
                                if s:
                                    continue          # EINTR -> RETRY (pargs 未反映, 何も消費していない)
                            break                     # 以降ブロックし続ける(正常)
                        if not ring and closing:
                            thread_exit_reason = "closing"; break
                        args_msgbufcount = len(user_bufs)
                        count = 0
                        k_msgbufcount = args_msgbufcount
                        batch = []
                        while count < 8 and ring:
                            h = ring[0]
                            if h:
                                if k_msgbufcount <= 0:
                                    break
                                k_msgbufcount -= 1
                                buf = user_bufs[k_msgbufcount]
                                kernel_used.append(buf)
                                batch.append(("msg", buf))
                            else:
                                batch.append(("evt", None))
                            ring.pop(0)
                            count += 1
                        # 成功 -> copyout される
                        ret_count = count
                        del user_bufs[k_msgbufcount:]
                        if ret_count == 0:
                            thread_exit_reason = "count==0"; break
                        delivered.extend(batch)
                    if thread_exit_reason == "count==0" and not closing:
                        viol.setdefault("D3: closing でないのに completion_thread が終了", hdrs)
                    if len(delivered) != len(hdrs) and thread_exit_reason != "closing" and not ring == []:
                        viol.setdefault("D1: completion の取りこぼし", hdrs)
                    if len(delivered) != len(hdrs):
                        viol.setdefault("D1: completion の取りこぼし", hdrs)
                    used = [b for k, b in delivered if k == "msg"]
                    if len(set(used)) != len(used) or set(used) & set(user_bufs):
                        viol.setdefault("D2: msgbuf の二重使用", hdrs)
    return n_paths, viol


if __name__ == "__main__":
    print("#### モデルC: BLOCKING バルク転送 + シグナル (QUEUE_BULK_* ioctl)")
    for name, (k, co, ar) in VARIANTS.items():
        for nth, sigs in ((1, 2), (2, 2)):
            n, viol = model_c(k, co, ar, nth, sigs)
            print("== %s  [スレッド%d, シグナル最大%d]: %d 状態" % (name, nth, sigs, n))
            if not viol:
                print("   違反なし (C1-C4 成立)")
            for v, tr in sorted(viol.items()):
                print("   違反: " + v)
                print("      反例: " + " -> ".join(tr))
    print("#### モデルD: AWAIT_COMPLETION / completion_thread")
    n, viol = model_d(10, 2)
    print("== NetBSD 現行: %d 経路" % n)
    print("   違反なし (D1-D3 成立)" if not viol else "\n".join("   違反: %s 反例=%s" % (v, w) for v, w in viol.items()))
