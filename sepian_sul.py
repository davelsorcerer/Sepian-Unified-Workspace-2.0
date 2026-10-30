"""
Sepian Unified Link (SUL) — node-to-node messaging between Sepian nodes.

Framing
-------
Messages are newline-delimited JSON. The previous implementation sent raw
JSON with no delimiter and parsed whole recv() buffers, which broke the
link permanently the first time TCP split, coalesced, or truncated a
message — and a JSON parse error tore the connection down. Node payloads
here are large (diffs, audit text), so that was not an edge case: it was
guaranteed to fail on real traffic. json.dumps escapes newlines inside
strings, so a newline is always a safe frame boundary.

Reliability
-----------
Both roles now reconnect forever. The old client `break`ed out of its
retry loop as soon as a connection ended, so one dropout was fatal until
the app restarted, and the server accepted exactly one connection for the
lifetime of the process.

Identity
--------
Each side announces its name on connect, so receivers can attribute
messages instead of trusting a hardcoded "Adam" on the wire.
"""

import json
import logging
import socket
import threading
import time

logger = logging.getLogger("SepianSUL")
# sepianai.py never calls logging.basicConfig(), so without a handler every
# SUL message is silently dropped and a dead link looks identical to a
# healthy one. Attach stdout (redirected to launch_logs/sepianai.log).
if not logger.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("[SUL] %(levelname)s: %(message)s"))
    logger.addHandler(_h)
    logger.setLevel(logging.INFO)
    logger.propagate = False

RECONNECT_DELAY = 5.0
MAX_LINE_BYTES = 8 * 1024 * 1024   # refuse absurd frames rather than balloon


class SepianSUL:
    """Sepian-to-Sepian socket link. One node dials out, the other listens."""

    def __init__(self, host='0.0.0.0', port=9999, is_server=False, name=None):
        self.host = host
        self.port = port
        self.is_server = is_server
        self.name = name or "sepian"

        self.socket = None
        self.connection = None
        self.running = False

        self.on_message_received = None   # Callback: fn(dict)

        self._thread = None
        self._peers = {}                   # name -> socket, for the server
        self._peer_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._warned_down = False
        # Liveness, owned by the reader threads: name -> bool for a server,
        # a single flag for a client. See is_connected().
        self._live = {}
        self._live_lock = threading.Lock()
        self._client_live = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self):
        if self.running:
            return
        self.running = True
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="sul-link")
        self._thread.start()
        role = "server" if self.is_server else "client"
        where = f"{self.host}:{self.port}"
        logger.info(f"SUL {role} '{self.name}' started -> {where}")

    def stop(self):
        """Stop the link and release the port.

        The listening socket is closed and the bound port released
        synchronously. The accept loop runs on a daemon thread, so
        returning before the OS has reclaimed the port lets an immediate
        restart fail with EADDRINUSE — which is what made "stop then start
        again on the same port" unreliable.
        """
        self.running = False
        # Wake a blocking accept() immediately.
        srv, self.socket = self.socket, None
        if srv is not None:
            try:
                srv.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                srv.close()
            except OSError:
                pass
        conn, self.connection = self.connection, None
        if conn is not None:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass
        self._client_live = False
        with self._live_lock:
            self._live.clear()
        with self._peer_lock:
            peers = list(self._peers.values())
            self._peers.clear()
        for p in peers:
            # shutdown() before close() is required, not cosmetic: a
            # thread already blocked in recv() on that socket is NOT woken
            # by close() alone, so without this the peer's reader stays
            # parked forever and it never learns the link went down.
            try:
                p.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                p.close()
            except OSError:
                pass
        # Give the listener thread a moment to unwind before we return,
        # so the caller can bind the same port straight away.
        t = self._thread
        if t is not None and t.is_alive() and \
                t is not threading.current_thread():
            t.join(timeout=2.0)

    def is_connected(self):
        """True when a peer is connected and its reader has not seen EOF.

        A bare `connection is not None` check is not enough: a TCP socket
        stays open after the far end goes away, so sending on it appears
        to succeed while the payload is silently dropped. That is what made
        callers wait out a timeout against a dead peer.

        Liveness is owned by the reader thread, which is the only thing
        that can observe EOF without racing. Probing the socket from here
        does not work: Python's select() does not report POLLHUP in the
        exceptional set, so a hung-up peer looks identical to a healthy
        one, and a non-blocking peek on the same descriptor fights the
        reader.
        """
        if self.is_server:
            with self._live_lock:
                return bool(self._live) and any(self._live.values())
        return bool(self._client_live)

    def peers(self):
        """Names of connected peers (informational)."""
        with self._peer_lock:
            return sorted(self._peers)

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------

    def _run(self):
        if self.is_server:
            self._run_server()
        else:
            self._run_client()

    def _run_client(self):
        while self.running:
            sock = None
            try:
                sock = socket.create_connection((self.host, self.port),
                                                timeout=10)
                # Never block a send on the 10s connect timeout.
                sock.settimeout(None)
                # Only publish once connect() has actually succeeded;
                # assigning first made is_connected() lie.
                self.connection = sock
                self._client_live = True
                self._warned_down = False
                logger.info(f"SUL connected to {self.host}:{self.port}")
                self._send_on(sock, self._hello())
                self._read_loop(sock)
                logger.info("SUL peer closed the connection")
            except OSError as e:
                if not self._warned_down:
                    logger.warning(
                        f"SUL client cannot reach {self.host}:{self.port} "
                        f"({e}). Retrying every {RECONNECT_DELAY:.0f}s. The "
                        f"peer must be listening as a SUL server on that port."
                    )
                    self._warned_down = True
            except Exception as e:
                logger.error(f"SUL client error: {e}")
            finally:
                self.connection = None
                self._client_live = False
                try:
                    if sock:
                        sock.close()
                except Exception:
                    pass
            if self.running:
                time.sleep(RECONNECT_DELAY)

    def _run_server(self):
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind((self.host, self.port))
            srv.listen(8)
        except OSError as e:
            logger.error(f"SUL server cannot bind {self.host}:{self.port}: {e}")
            try:
                srv.close()
            except OSError:
                pass
            return
        # Publish only after bind+listen succeed, so is_connected() and
        # stop() never see a half-built listener.
        self.socket = srv
        logger.info(f"SUL server '{self.name}' listening on "
                    f"{self.host}:{self.port}")

        srv.settimeout(1.0)
        while self.running:
            try:
                conn, addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if not self.running:
                try:
                    conn.close()
                except OSError:
                    pass
                break
            logger.info(f"SUL peer connected from {addr[0]}")
            peer_name = self._read_hello(conn) or addr[0]
            with self._peer_lock:
                self._peers[peer_name] = conn
            with self._live_lock:
                self._live[peer_name] = True
            self._warned_down = False
            # One reader thread per peer so a slow or dead peer cannot
            # block the accept loop or another peer.
            threading.Thread(target=self._serve_peer,
                             args=(conn, peer_name or addr[0]),
                             daemon=True).start()

    def _serve_peer(self, conn, peer_name):
        try:
            self._read_loop(conn, peer_name)
        finally:
            # The reader is the authority on liveness: it only returns on
            # EOF or a hard error.
            with self._live_lock:
                self._live[peer_name] = False
            with self._peer_lock:
                for name, sock in list(self._peers.items()):
                    if sock is conn:
                        self._peers.pop(name, None)
            try:
                conn.close()
            except Exception:
                pass
            logger.info(f"SUL peer '{peer_name}' disconnected")

    def _read_loop(self, conn, peer_name=None):
        """Read newline-delimited JSON frames, tolerating partial reads."""
        buf = b""
        while self.running:
            try:
                chunk = conn.recv(65536)
            except OSError as e:
                logger.info(f"SUL recv from {peer_name or 'peer'} ended: {e}")
                return
            if not chunk:
                return
            buf += chunk
            if len(buf) > MAX_LINE_BYTES:
                logger.error("SUL frame exceeded size limit; dropping link")
                return
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if not line.strip():
                    continue
                self._dispatch(line, peer_name)
            # No newline yet: keep buffering. This is the case the old
            # implementation got wrong.

    def _dispatch(self, line, peer_name=None):
        try:
            message = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            # One bad frame must not kill the link.
            logger.warning(f"SUL dropping unparseable frame: {e}")
            return
        if not isinstance(message, dict):
            logger.warning(f"SUL dropping non-object frame: {type(message)}")
            return
        if message.get("type") == "hello":
            return
        if not message.get("sender") and peer_name:
            message["sender"] = peer_name
        if self.on_message_received:
            try:
                self.on_message_received(message)
            except Exception as e:
                logger.error(f"SUL message handler raised: {e}")
        else:
            logger.warning("SUL message arrived with no handler set")

    def _read_hello(self, conn):
        """Read the peer's identity frame. Returns its name, or None."""
        conn.settimeout(10)
        buf = b""
        try:
            while b"\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return None
                buf += chunk
                if len(buf) > 65536:
                    return None
            line = buf.split(b"\n", 1)[0]
            hello = json.loads(line.decode("utf-8"))
            if isinstance(hello, dict) and hello.get("type") == "hello":
                name = hello.get("name", "peer")
                logger.info(f"SUL peer identified itself as '{name}'")
                return name
        except (OSError, ValueError, UnicodeDecodeError):
            pass
        finally:
            conn.settimeout(None)
        return None

    # ------------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------------

    def _hello(self):
        return {"type": "hello", "name": self.name, "role":
                "server" if self.is_server else "client"}

    def _send_on(self, conn, message_dict):
        try:
            payload = json.dumps(message_dict).encode("utf-8") + b"\n"
            conn.sendall(payload)
            return True
        except OSError as e:
            logger.error(f"SUL send failed: {e}")
            return False

    def send(self, message_dict):
        """Send a structured JSON message to the peer(s)."""
        if isinstance(message_dict, dict):
            message_dict.setdefault("sender", self.name)
        # Ask the socket whether it is really usable; self.connection can
        # outlive the peer by minutes and a send on it looks successful
        # while going nowhere.
        if not self.is_connected():
            if not self._warned_down:
                logger.warning("SUL: no peer connected; message not sent.")
                self._warned_down = True
            return False
        targets = []
        if self.is_server:
            with self._peer_lock:
                targets = list(self._peers.values())
        else:
            targets = [self.connection] if self.connection else []
        if not targets:
            if not self._warned_down:
                logger.warning("SUL: no peer connected; message not sent.")
                self._warned_down = True
            return False
        ok = True
        with self._send_lock:
            for conn in targets:
                ok = self._send_on(conn, message_dict) and ok
        return ok



