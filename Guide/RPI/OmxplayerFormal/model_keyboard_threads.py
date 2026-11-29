#!/usr/bin/env python3
"""
モデルB: メインスレッドと Keyboard スレッドの全インターリーブ探索 + データ競合検出.

happens-before 関係をベクタクロックで追跡し (pthread_create / pthread_join を同期辺とする),
同一オブジェクトへの衝突アクセス(少なくとも一方が書き込み)が HB で順序付けられていない
インターリーブを「データ競合」として報告する。C++11 では非 atomic の競合は未定義動作で,
std::map / std::string では木構造・ヒープ破壊 -> 不定期のクラッシュとなる。

対象コード (omxplayer.cpp:1018-1025, Keyboard.cpp):
  main:   kb = new Keyboard();        // ctor 内で Create() -> pthread_create
          (ctor 末尾) m_action = -1;
          kb->setKeymap(keymap);      // std::map 代入 (書き込み)
          kb->setDbusName(name);      // std::string 代入 (書き込み)
          ... loop: getEvent()        // ret = m_action; m_action = -1;
  thread: Process(): Hit() が真なら
          m_keymap[ch[0]]             // operator[]: 読み込み + 挿入(書き込み)
          send_action(): m_action = a; m_dbus_name.c_str() を読む
"""
import sys


def vc_join(a, b):
    return tuple(max(x, y) for x, y in zip(a, b))


def hb(a, b):
    return all(x <= y for x, y in zip(a, b))


def program(fixed):
    """各スレッドの操作列: (kind, obj, access) kind in {op, spawn, join}"""
    if not fixed:
        main = [
            ("spawn", None, None),               # ctor 内 Create()
            ("op", "m_action", "W"),             # ctor 末尾 m_action = -1
            ("op", "m_keymap", "W"),             # setKeymap
            ("op", "m_dbus_name", "W"),          # setDbusName
            ("op", "m_action", "R"),             # getEvent: ret = m_action
            ("op", "m_action", "W"),             #           m_action = -1
            ("join", None, None),                # Close() -> StopThread
        ]
        thread = [
            ("op", "m_keymap", "W"),             # m_keymap[ch] (operator[] は挿入しうる)
            ("op", "m_action", "W"),             # send_action: m_action = action
            ("op", "m_dbus_name", "R"),          # m_dbus_name.c_str()
        ]
    else:
        # 修正版: 設定を済ませてから Start() でスレッド生成, m_keymap は find() で読み取りのみ,
        # m_action は std::atomic<int> (exchange) => 競合対象外
        main = [
            ("op", "m_action", "W"),             # ctor: m_action = -1 (生成前)
            ("op", "m_keymap", "W"),             # setKeymap
            ("op", "m_dbus_name", "W"),          # setDbusName
            ("spawn", None, None),               # Start()
            ("op", "m_action", "A"),             # atomic exchange
            ("join", None, None),
        ]
        thread = [
            ("op", "m_keymap", "R"),             # find()
            ("op", "m_action", "A"),             # atomic store
            ("op", "m_dbus_name", "R"),
        ]
    return main, thread


def conflict(a1, a2):
    if a1 == "A" and a2 == "A":
        return False
    return a1 in ("W", "A") or a2 in ("W", "A")


def explore(fixed):
    main, thread = program(fixed)
    races = {}
    n_paths = 0
    # state: pc_main, pc_thr, spawned, vc_main, vc_thr, history[(tid,obj,acc,vc)], trace
    stack = [(0, 0, False, (1, 0), (0, 0), (), ())]
    while stack:
        pm, pt, sp, vm, vt, hist, tr = stack.pop()
        moved = False
        # main step
        if pm < len(main):
            kind, obj, acc = main[pm]
            if kind == "join" and pt < len(thread):
                pass                          # join はスレッド終了まで待つ
            else:
                nvm, nvt, nsp, nh = vm, vt, sp, hist
                if kind == "spawn":
                    nsp = True
                    nvt = vc_join(vt, vm)
                    nvt = (nvt[0], nvt[1] + 1)
                elif kind == "join":
                    nvm = vc_join(vm, vt)
                else:
                    for (tid, o, a, v) in hist:
                        if tid == 1 and o == obj and conflict(a, acc) and not hb(v, vm):
                            races.setdefault(obj, tr + (("main", obj, acc),))
                    nh = hist + ((0, obj, acc, vm),)
                nvm = (nvm[0] + 1, nvm[1])
                stack.append((pm + 1, pt, nsp, nvm, nvt, nh, tr + (("main", kind if kind != "op" else obj, acc),)))
                moved = True
        # thread step
        if sp and pt < len(thread):
            kind, obj, acc = thread[pt]
            nh = hist
            for (tid, o, a, v) in hist:
                if tid == 0 and o == obj and conflict(a, acc) and not hb(v, vt):
                    races.setdefault(obj, tr + (("kbd", obj, acc),))
            nh = hist + ((1, obj, acc, vt),)
            nvt = (vt[0], vt[1] + 1)
            stack.append((pm, pt + 1, sp, vm, nvt, nh, tr + (("kbd", obj, acc),)))
            moved = True
        if not moved:
            n_paths += 1
    return n_paths, races


if __name__ == "__main__":
    for fixed in (False, True):
        n, races = explore(fixed)
        print("== %s: %d 個のインターリーブを網羅探索" % ("修正版" if fixed else "現行コード", n))
        if not races:
            print("   データ競合なし")
        for obj, tr in races.items():
            print("   データ競合: %s" % obj)
            print("      反例トレース: " + " -> ".join("%s:%s%s" % (t, o, "(" + a + ")" if a else "") for t, o, a in tr))
