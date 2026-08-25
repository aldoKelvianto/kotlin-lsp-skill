import socket
import threading
import unittest

from scripts.lsp_client import SocketTransport, frame_message, parse_headers


class TestFraming(unittest.TestCase):
    def test_frame_message_uses_byte_length_not_char_length(self):
        # 'é' is 2 bytes in UTF-8 but 1 char — Content-Length must be bytes.
        payload = {"jsonrpc": "2.0", "method": "x", "params": {"s": "é"}}
        framed = frame_message(payload)
        header, body = framed.split(b"\r\n\r\n", 1)
        declared = int(header.decode().split(":")[1].strip())
        self.assertEqual(declared, len(body))

    def test_parse_headers_is_case_insensitive(self):
        self.assertEqual(parse_headers([b"CONTENT-LENGTH: 42\r\n"]), {"content-length": "42"})


class TestSocketTransport(unittest.TestCase):
    def test_read_exact_reassembles_across_packet_boundaries(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]

        def serve():
            conn, _ = server.accept()
            conn.sendall(b"hel")   # deliberately split
            conn.sendall(b"lo")
            conn.close()

        threading.Thread(target=serve, daemon=True).start()
        t = SocketTransport("127.0.0.1", port)
        self.assertEqual(t.read_exact(5), b"hello")
        t.close()
        server.close()
