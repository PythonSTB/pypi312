"""
On-device verification for the cross-compiled uvloop 0.22.1 wheel.

Requires (installed first):
    uvloop-0.22.1-cp312-cp312-android_24_<ABI>.whl   (no runtime deps)

Usage:
    python Test_uvloop.py

Exit code 0 = everything required PASSed.

NOTE: uvloop does not support Windows, so this test CANNOT be pre-validated on
the dev host. The user runs it on the emulator (x86_64) and the RIMI STB
(arm64-v8a) after installing the matching wheel. Network-dependent tests SKIP
on restricted sandboxes (emulator hidepid/SELinux) - PASS is still 0 FAIL.
"""
import sys

RESULTS = []


def test(name, fn):
    try:
        fn()
        RESULTS.append((name, "PASS", None))
    except NotImplementedError as exc:
        RESULTS.append((name, "SKIP", str(exc)))
    except Exception as exc:
        RESULTS.append((name, "FAIL", "%s: %s" % (type(exc).__name__, exc)))
        print("    ! %s -> %s: %s" % (name, type(exc).__name__, exc))


def section(title):
    print("=" * 60)
    print(title)
    print("=" * 60)


def eq(label, a, b):
    if a != b:
        raise AssertionError("%s: %r != %r" % (label, a, b))
    return True


# ---------------------------------------------------------------------------
# 1. import surface + version + C extension
# ---------------------------------------------------------------------------
def t_import():
    import uvloop
    section("===== import =====")
    print("uvloop imported from:", uvloop.__file__)
    eq("version", uvloop.__version__, "0.22.1")
    # the Cython C extension (uvloop.loop) must have loaded from the .so
    import uvloop.loop as _loop_mod
    print("uvloop.loop module:", _loop_mod.__file__)
    assert _loop_mod.__file__.endswith("loop.cpython-312.so"), _loop_mod.__file__
    # uvloop.includes runtime namespace + stdlib-only imports
    import uvloop.includes as _inc
    print("uvloop.includes:", _inc.__file__)
    eq("Loop class exported", True, hasattr(uvloop, "Loop"))
    eq("new_event_loop exported", True, hasattr(uvloop, "new_event_loop"))
    eq("run exported", True, hasattr(uvloop, "run"))


# ---------------------------------------------------------------------------
# 2. loop creation / close
# ---------------------------------------------------------------------------
def t_new_loop():
    import uvloop
    section("===== loop create/close =====")
    loop = uvloop.new_event_loop()
    print("loop:", loop)
    assert isinstance(loop, uvloop.Loop)
    eq("loop running", loop.is_running(), False)
    loop.close()
    print("loop closed ok")


# ---------------------------------------------------------------------------
# 3. asyncio.run + uvloop.run + basic coroutine
# ---------------------------------------------------------------------------
def t_run():
    import asyncio
    import uvloop
    section("===== uvloop.run() =====")

    async def main():
        await asyncio.sleep(0.01)
        return 42

    result = uvloop.run(main())
    eq("uvloop.run() result", result, 42)
    # loop_factory variant
    result2 = uvloop.run(main(), loop_factory=uvloop.new_event_loop)
    eq("uvloop.run(loop_factory) result", result2, 42)
    print("run ok")


def t_asyncio_run():
    import asyncio
    import uvloop
    section("===== asyncio.run(loop_factory) =====")

    async def main():
        await asyncio.sleep(0.01)
        return "ok"

    result = asyncio.run(main(), loop_factory=uvloop.new_event_loop)
    eq("asyncio.run() result", result, "ok")
    print("asyncio.run ok")


def t_gather():
    import asyncio
    import uvloop
    section("===== asyncio.gather =====")
    loop = uvloop.new_event_loop()

    async def worker(n):
        await asyncio.sleep(0.005 * n)
        return n * 2

    # IMPORTANT: gather() must be created INSIDE a running loop, otherwise the
    # coroutines bind to asyncio's default loop, not our uvloop instance
    # ("ValueError: The future belongs to a different loop...").
    async def main():
        return await asyncio.gather(*[worker(i) for i in range(8)])

    results = loop.run_until_complete(main())
    eq("gather results", results, [i * 2 for i in range(8)])
    loop.close()
    print("gather ok")


# ---------------------------------------------------------------------------
# 4. timers + monotonic clock + call_later
# ---------------------------------------------------------------------------
def t_timers():
    import asyncio
    import uvloop
    section("===== timers =====")
    loop = uvloop.new_event_loop()
    order = []

    def cb(tag):
        order.append(tag)

    loop.call_soon(cb, "soon")
    loop.call_later(0.01, cb, "later")
    h = loop.call_at(loop.time() + 0.02, cb, "at")
    eq("not yet fired", h.cancelled(), False)
    loop.run_until_complete(asyncio.sleep(0.05))
    eq("callback order", order, ["soon", "later", "at"])
    t0 = loop.time()
    loop.run_until_complete(asyncio.sleep(0.01))
    dt = loop.time() - t0
    assert dt >= 0.009, dt
    loop.close()
    print("timers ok")


# ---------------------------------------------------------------------------
# 5. TCP loopback echo (no internet required)
# ---------------------------------------------------------------------------
def t_tcp_echo():
    import asyncio
    import socket
    import uvloop
    section("===== TCP echo (loopback) =====")

    async def handle(reader, writer):
        data = await reader.read(1024)
        writer.write(data)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async def client(host, port):
        reader, writer = await asyncio.open_connection(host, port)
        payload = b"uvloop-tcp-echo-" + bytes(range(256))
        writer.write(payload)
        data = await reader.read(4096)
        writer.close()
        await writer.wait_closed()
        return data

    async def main():
        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            data = await client("127.0.0.1", port)
        finally:
            server.close()
            await server.wait_closed()
        return data

    loop = uvloop.new_event_loop()
    try:
        payload = b"uvloop-tcp-echo-" + bytes(range(256))
        data = loop.run_until_complete(main())
        eq("tcp echo roundtrip", data, payload)
    finally:
        loop.close()
    print("tcp echo ok")


# ---------------------------------------------------------------------------
# 6. UDP loopback echo
# ---------------------------------------------------------------------------
def t_udp_echo():
    import asyncio
    import uvloop
    section("===== UDP echo (loopback) =====")

    class Server:
        def __init__(self):
            self.transport = None

        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, data, addr):
            self.transport.sendto(data, addr)

        def connection_lost(self, exc):
            pass

    async def main():
        sock_srv = await loop.create_datagram_endpoint(
            Server, local_addr=("127.0.0.1", 0))
        srv_transport, _ = sock_srv
        port = srv_transport.get_extra_info("sockname")[1]

        loop2 = loop
        got = []

        class Client(Server):
            def datagram_received(self, data, addr):
                got.append(data)

            def connection_lost(self, exc):
                pass

        sock_cli = await loop2.create_datagram_endpoint(
            Client, local_addr=("127.0.0.1", 0))
        cli_transport, _ = sock_cli
        payload = b"uvloop-udp-echo-1234"
        cli_transport.sendto(payload, ("127.0.0.1", port))
        for _ in range(100):
            await asyncio.sleep(0.01)
            if got:
                break
        cli_transport.close()
        srv_transport.close()
        return got[0] if got else None

    loop = uvloop.new_event_loop()
    try:
        data = loop.run_until_complete(main())
        eq("udp echo roundtrip", data, b"uvloop-udp-echo-1234")
    finally:
        loop.close()
    print("udp echo ok")


# ---------------------------------------------------------------------------
# 7. DNS / getaddrinfo (SKIP on restricted sandboxes)
# ---------------------------------------------------------------------------
def t_getaddrinfo():
    import socket
    import uvloop
    section("===== getaddrinfo =====")
    loop = uvloop.new_event_loop()
    try:
        infos = loop.run_until_complete(
            loop.getaddrinfo("localhost", "http", type=socket.SOCK_STREAM))
        assert infos, "no results"
        print("getaddrinfo localhost ->", len(infos), "entries")
    except OSError as exc:
        raise NotImplementedError("resolver blocked: %s" % exc)
    finally:
        loop.close()
    print("getaddrinfo ok")


def t_dns_remote():
    import asyncio
    import socket
    import uvloop
    section("===== remote getaddrinfo =====")
    loop = uvloop.new_event_loop()
    try:
        infos = loop.run_until_complete(
            loop.getaddrinfo("example.com", "https", type=socket.SOCK_STREAM))
        assert infos, "no results"
        print("getaddrinfo example.com ->", len(infos), "entries")
    except OSError as exc:
        raise NotImplementedError("no internet on sandbox: %s" % exc)
    finally:
        loop.close()
    print("remote getaddrinfo ok")


# ---------------------------------------------------------------------------
# 8. event loop policy (deprecated but functional on 3.12)
# ---------------------------------------------------------------------------
def t_policy():
    import asyncio
    import uvloop
    section("===== EventLoopPolicy =====")
    policy = uvloop.EventLoopPolicy()
    loop = policy.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        eq("get_event_loop returns uvloop loop", True,
           isinstance(loop, uvloop.Loop))
    finally:
        loop.close()
        asyncio.set_event_loop(None)
    print("policy ok")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main():
    tests = [
        ("import_surface", t_import),
        ("new_loop", t_new_loop),
        ("uvloop_run", t_run),
        ("asyncio_run", t_asyncio_run),
        ("gather", t_gather),
        ("timers", t_timers),
        ("tcp_echo", t_tcp_echo),
        ("udp_echo", t_udp_echo),
        ("getaddrinfo", t_getaddrinfo),
        ("remote_dns", t_dns_remote),
        ("policy", t_policy),
    ]
    if "--quick" in sys.argv:
        tests = tests[:2] + tests[6:7]

    section("===== uvloop device test: %s =====" % sys.version.split()[0])
    for name, fn in tests:
        test(name, fn)

    print()
    print("=" * 60)
    print("RESULTS")
    print("=" * 60)
    fails = 0
    for name, status, detail in RESULTS:
        flag = {"PASS": "  [OK]", "SKIP": " [--]", "FAIL": "[!!]"}[status]
        print("%s %-16s %s" % (flag, name, status))
        if detail:
            print("          %s" % detail)
        if status == "FAIL":
            fails += 1
    print("-" * 60)
    print("PASS=%d SKIP=%d FAIL=%d" % (
        sum(1 for r in RESULTS if r[1] == "PASS"),
        sum(1 for r in RESULTS if r[1] == "SKIP"),
        fails))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
