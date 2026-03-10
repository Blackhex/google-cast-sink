import ssl, socket, struct, time, json, sys

HOST = '192.168.50.132'
PORT = 8009
VIDEO_URL = sys.argv[1] if len(sys.argv) > 1 else "http://commondatastorage.googleapis.com/gtv-videos-bucket/sample/BigBuckBunny.mp4"

ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE
sock = ctx.wrap_socket(socket.socket(), server_hostname=HOST)
sock.settimeout(10)

def encode_varint(v):
    r = b''
    while v > 127:
        r += bytes([(v & 0x7F) | 0x80])
        v >>= 7
    r += bytes([v])
    return r

def encode_string(field_num, s):
    b = s.encode('utf-8')
    return bytes([(field_num << 3) | 2]) + encode_varint(len(b)) + b

def send_cast_msg(s, src, dst, ns, payload):
    msg = bytes([0x08, 0x00])
    msg += encode_string(2, src)
    msg += encode_string(3, dst)
    msg += encode_string(4, ns)
    msg += bytes([0x28, 0x00])
    msg += encode_string(6, json.dumps(payload))
    s.send(struct.pack('>I', len(msg)) + msg)

def recv_cast_msg(s):
    header = b''
    while len(header) < 4:
        chunk = s.recv(4 - len(header))
        if not chunk:
            raise ConnectionError("Connection closed")
        header += chunk
    length = struct.unpack('>I', header)[0]
    data = b''
    while len(data) < length:
        chunk = s.recv(length - len(data))
        if not chunk:
            raise ConnectionError("Connection closed")
        data += chunk
    return data

try:
    sock.connect((HOST, PORT))
    print(f'Connected to {HOST}:{PORT}')
    print(f'TLS: {sock.version()}, cipher: {sock.cipher()[0]}')

    # CONNECT to receiver
    send_cast_msg(sock, 'sender-0', 'receiver-0',
        'urn:x-cast:com.google.cast.tp.connection',
        {"type": "CONNECT", "origin": {}})

    # GET_STATUS
    send_cast_msg(sock, 'sender-0', 'receiver-0',
        'urn:x-cast:com.google.cast.receiver',
        {"type": "GET_STATUS", "requestId": 1})
    print('Sent GET_STATUS, waiting for response...')
    resp = recv_cast_msg(sock)
    print(f'Receiver status OK ({len(resp)} bytes)')

    # LAUNCH
    send_cast_msg(sock, 'sender-0', 'receiver-0',
        'urn:x-cast:com.google.cast.receiver',
        {"type": "LAUNCH", "appId": "94D6EAF4", "requestId": 2})
    print('Sent LAUNCH, waiting for response...')
    resp = recv_cast_msg(sock)
    print(f'App launched ({len(resp)} bytes)')

    # CONNECT to transport
    send_cast_msg(sock, 'sender-0', 'transport-0',
        'urn:x-cast:com.google.cast.tp.connection',
        {"type": "CONNECT", "origin": {}})
    print('Connected to transport')

    # LOAD media
    send_cast_msg(sock, 'sender-0', 'transport-0',
        'urn:x-cast:com.google.cast.media',
        {"type": "LOAD", "requestId": 3, "autoplay": True,
         "media": {
            "contentId": VIDEO_URL,
            "contentType": "video/mp4",
            "streamType": "BUFFERED"
         }})
    print(f'Sent LOAD: {VIDEO_URL}')
    print('Waiting for media status response...')
    resp = recv_cast_msg(sock)
    print(f'Media loaded ({len(resp)} bytes)')

    # Keep connection alive with heartbeats
    print('Playing... Press Ctrl+C to stop.')
    while True:
        time.sleep(5)
        send_cast_msg(sock, 'sender-0', 'receiver-0',
            'urn:x-cast:com.google.cast.tp.heartbeat',
            {"type": "PING"})
        recv_cast_msg(sock)

except KeyboardInterrupt:
    print('\nStopping...')
    send_cast_msg(sock, 'sender-0', 'transport-0',
        'urn:x-cast:com.google.cast.media',
        {"type": "STOP", "requestId": 99})
except Exception as e:
    print(f'Error: {e}')
finally:
    sock.close()
