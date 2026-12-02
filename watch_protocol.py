"""Huawei Watch GT 4 RFCOMM framing and companion authentication.

Wire format and HiChain ISO exchange documented by Gadgetbridge and JoyoFit.
See https://github.com/dzulfikar08/joyofit/blob/master/protocol/README.md.
"""

import binascii
from collections import Counter
from datetime import datetime, time as clock_time, timedelta
import hashlib
import hmac
import json
import secrets
import select
import struct
import time

from cryptography.hazmat.primitives import hashes, padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


class ProtocolError(Exception):
    pass


class CommandRejected(ProtocolError):
    pass


class BindRequired(ProtocolError):
    pass


class AuthenticationLost(ProtocolError):
    pass


class AccountMismatch(ProtocolError):
    pass


PIN_PROTOCOL_KEYS = (
    bytes.fromhex("70fb6c24035fdb552f38898aeede3f69"),
    bytes.fromhex("93acdef76acb09857dbfe5261aabcd78"),
    bytes.fromhex("9c2763a9cce134766de3ff6118200553"),
)
GROUP = "7B0BC0CBCE474F6C238D9661C63400B797B166EA7849B3A370FC73A9A236E989"
OK = 100000
SLEEP_DICTIONARY = 700013
TEMPERATURE_DICTIONARY = 400012
DICTIONARY_APP = b"hw.watch.health.filesync"
DICTIONARY_MODULE = b"hw.unitedevice.datadictionarysync"


def uint(value, size=1):
    return value.to_bytes(size, "big")


def tlv(*fields):
    encoded = bytearray()
    for tag, value in fields:
        length = len(value)
        if length >= 16384:
            raise ProtocolError("Watch field is too long")
        size = bytes((length,)) if length < 128 else bytes((0x80 | (length >> 7), length & 0x7f))
        encoded.extend(bytes((tag,)) + size + value)
    return bytes(encoded)


def fields(data):
    result = []
    pos = 0
    while pos < len(data):
        tag = data[pos]
        pos += 1
        length = 0
        for _ in range(3):
            if pos >= len(data):
                raise ProtocolError("Truncated Huawei field length")
            value = data[pos]
            pos += 1
            length = (length << 7) | (value & 127)
            if not value & 128:
                break
        else:
            raise ProtocolError("Invalid Huawei field length")
        if pos + length > len(data):
            raise ProtocolError("Truncated Huawei field value")
        result.append((tag, data[pos:pos + length]))
        pos += length
    return result


def frame(body):
    header = b"\x5a" + uint(len(body), 2) + body
    return header + uint(binascii.crc_hqx(header, 0), 2)


def hkdf(key, salt, info):
    return HKDF(hashes.SHA256(), 32, salt, info).derive(key)


def mac(key, data):
    return hmac.digest(key, data, "sha256")


def unhex(value):
    return bytes.fromhex(value)


def hexupper(value):
    return value.hex().upper()


class Watch:
    def __init__(self, connection):
        self.connection = connection
        self.buffer = bytearray()
        self.session_key = None
        self.counter = 0
        self.sent_commands = Counter()
        self.slice_size = 1022
        self.battery_event = None
        self.media_event = None
        self.fragment = None
        self.fragment_index = 0
        self.dictionary_available = None
        self.dictionary_sequence = 0

    def send(self, service, command, message, encrypted=True):
        if encrypted:
            if self.session_key is None:
                raise ProtocolError("Watch authentication is required")
            self.counter = (self.counter % 0xffffffff) + 1
            iv = secrets.token_bytes(12) + uint(self.counter, 4)
            body = AESGCM(self.session_key).encrypt(iv, message, None)
            message = tlv((0x7c, b"\x01"), (0x7d, iv), (0x7e, body))
        payload = bytes((service, command)) + message
        if len(payload) + 6 <= self.slice_size:
            self.connection.sendall(frame(b"\x00" + payload))
        else:
            chunk_size = self.slice_size - 7
            for index, offset in enumerate(range(0, len(payload), chunk_size)):
                kind = 1 if index == 0 else 3 if offset + chunk_size >= len(payload) else 2
                self.connection.sendall(frame(bytes((kind, index)) + payload[offset:offset + chunk_size]))
        self.sent_commands[service, command] += 1

    def read_frame(self, deadline):
        while time.monotonic() < deadline:
            if self.buffer and self.buffer[0] != 0x5a:
                del self.buffer[0]
                continue
            if len(self.buffer) >= 3:
                length = int.from_bytes(self.buffer[1:3], "big")
                if not 2 <= length <= 8192:
                    del self.buffer[0]
                    continue
                if len(self.buffer) >= length + 5:
                    raw = bytes(self.buffer[:length + 5])
                    del self.buffer[:length + 5]
                    if binascii.crc_hqx(raw[:-2], 0) != int.from_bytes(raw[-2:], "big"):
                        raise ProtocolError("Invalid watch frame checksum")
                    return raw[3:-2]
            self.connection.settimeout(max(0.01, deadline - time.monotonic()))
            block = self.connection.recv(4096)
            if not block:
                raise OSError("Watch closed the companion channel")
            self.buffer.extend(block)
        raise TimeoutError("Watch reply timed out")

    def read_message(self, deadline):
        while True:
            body = self.read_frame(deadline)
            if body[0] == 0:
                self.fragment = None
                payload = body[1:]
                break
            if body[:2] == b"\x01\x00":
                self.fragment = bytearray(body[2:])
                self.fragment_index = 1
                continue
            if (len(body) < 2 or body[0] not in (2, 3) or self.fragment is None
                    or body[1] != self.fragment_index or self.fragment_index >= 64):
                self.fragment = None
                raise ProtocolError("Unexpected watch fragment")
            self.fragment.extend(body[2:])
            self.fragment_index += 1
            if body[0] == 3:
                payload, self.fragment = self.fragment, None
                break
        if len(payload) < 2:
            raise ProtocolError("Missing watch command")
        service, command = payload[:2]
        message = bytes(payload[2:])
        if message.startswith(b"\x7c\x01\x01"):
            if self.session_key is None:
                raise ProtocolError("Encrypted reply before watch authentication")
            tags = dict(fields(message))
            message = AESGCM(self.session_key).decrypt(tags[0x7d], tags[0x7e], None)
        if (service, command) != (0x2c, 0x05):
            message = fields(message)
        return service, command, message

    def request(self, service, command, message=b"", *, encrypted=True, timeout=5):
        self.connection.settimeout(timeout)
        self.send(service, command, message, encrypted)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            incoming_service, incoming_command, response = self.read_message(deadline)
            if (incoming_service, incoming_command) == (service, command):
                status = int.from_bytes(dict(response).get(0x7f, uint(OK, 4)), "big")
                if status == 100004 and (service, command) in ((1, 8), (2, 1), (2, 4)):
                    raise AuthenticationLost("Watch companion session expired")
                if status != OK:
                    raise CommandRejected(f"Watch rejected {service:02x}/{command:02x} ({status})")
                return response
            self.dispatch_event(incoming_service, incoming_command, response)
        raise TimeoutError(f"Watch reply timed out for {service:02x}/{command:02x}")

    def dispatch_event(self, service, command, response):
        if (service, command) == (1, 0x27) and self.battery_event:
            try:
                percent = battery_percent(response)
            except ProtocolError:
                return
            self.battery_event(percent)
        elif service == 0x25 and self.session_key is not None and self.media_event:
            self.media_event(command, response)

    def can_read(self):
        if len(self.buffer) >= 3:
            length = int.from_bytes(self.buffer[1:3], "big")
            if self.buffer[0] != 0x5a or not 2 <= length <= 8192 or len(self.buffer) >= length + 5:
                return True
        return bool(select.select([self.connection], [], [], 0)[0])

    def read_events(self):
        deadline = time.monotonic() + 0.05
        try:
            for _ in range(8):
                if time.monotonic() >= deadline or not self.can_read():
                    break
                self.dispatch_event(*self.read_message(deadline))
        except TimeoutError:
            # The rest of a short frame may arrive on the next Bluetooth read.
            pass

    def negotiate(self, identity):
        link = dict(self.request(1, 1, tlv(*((tag, b"") for tag in range(1, 5))), encrypted=False))
        if link.get(7) != b"\x04":
            raise ProtocolError("This build supports the GT 4 HiChain3 protocol")
        self.slice_size = max(128, min(4096, int.from_bytes(link.get(2, b"\x03\xfe"), "big")))
        auth_version = link.get(5, b"\x00\x01")[1]
        pin_gcm = link.get(13) == b"\x01"
        device_status = dict(self.request(1, 0x16, tlv((1, b"")), encrypted=False))
        if device_status.get(1, b"\x00") not in (b"\x00", b"\x01", b"\xff"):
            raise ProtocolError("Watch companion is busy or expects a pairing action")
        options = [(1, b"\x04"), (2, b"\x01"), (5, identity), (3, b"\x01"),
                   (4, b"\x00"), (6, b""), (7, b"Omarchy")]
        if pin_gcm:
            options.append((13, b"\x01"))
        security = dict(self.request(1, 0x33, tlv(*options), encrypted=False))
        if security.get(1) != b"\x04" or security.get(2) not in (b"\x01", b"\x02"):
            raise ProtocolError("Watch returned unsupported companion authentication")
        return security[2] == b"\x01", auth_version, pin_gcm

    def authenticate(self, identity, token, *, allow_bind=False, save_token=None, before_confirmation=None):
        first, version, pin_gcm = self.negotiate(identity)
        if first or token is None:
            if not allow_bind:
                raise BindRequired("Confirm companion pairing to sync with Linux")
            key = PIN_PROTOCOL_KEYS[min(max(version, 1), 3) - 1]
            pin = dict(self.request(1, 0x2c, tlv((1, b"")), encrypted=False, timeout=15))
            if pin_gcm:
                plain = AESGCM(key).decrypt(pin[2], pin[1], None)
            else:
                decryptor = Cipher(algorithms.AES(key), modes.CBC(pin[2])).decryptor()
                unpadder = padding.PKCS7(128).unpadder()
                plain = unpadder.update(decryptor.update(pin[1]) + decryptor.finalize()) + unpadder.finalize()
            if before_confirmation:
                before_confirmation()
            token = self.hichain(identity, hashlib.sha256(hexupper(plain).encode("ascii")).digest(), pairing=True)
            if save_token:
                save_token(token)
        self.session_key = self.hichain(identity, token, pairing=False)

    def hichain(self, identity, key, *, pairing):
        operation = 1 if pairing else 2
        request_id = int(time.time() * 1000)
        local_nonce = secrets.token_bytes(16)
        seed = secrets.token_bytes(32)
        wait = 45 if pairing else 7

        def exchange(step, **values):
            body = {
                "authForm": 0, "groupAndModuleVersion": "2.0.1", "message": step if pairing else step | 0x10,
                "payload": {"version": {"minVersion": "1.0.0", "currentVersion": "2.0.16"}, **values},
            }
            if pairing:
                body.update(requestId=str(request_id), groupId=GROUP, groupName="health_group_name",
                            groupOp=2, groupType=256, peerDeviceId=identity.decode("ascii"),
                            connDeviceId=identity.decode("ascii"), appId="com.huawei.health", ownerName="")
            elif step in (1, 2):
                body["isDeviceLevel"] = False
            reply = dict(self.request(1, 0x28, tlv((1, json.dumps(body, separators=(",", ":")).encode()),
                                                (2, uint(operation)), (3, uint(request_id, 8))),
                                      encrypted=False, timeout=wait))
            if reply.get(4) != b"\x00":
                return None
            payload = json.loads(reply[1].rstrip(b"\x00"))["payload"]
            if payload.get("errorCode", 0):
                raise ProtocolError(f"Watch rejected companion authentication ({payload['errorCode']})")
            return payload

        extras = {} if pairing else {"pkgName": "com.huawei.devicegroupmanage", "serviceType": GROUP, "keyLength": 32}
        response = exchange(1, isoSalt=hexupper(local_nonce), peerAuthId=hexupper(identity), operationCode=operation,
                            seed=hexupper(seed), peerUserType=0, **extras)
        if not response:
            raise ProtocolError("Watch did not accept the companion pairing request")
        peer_nonce, peer_id = unhex(response["isoSalt"]), unhex(response["peerAuthId"])
        psk = mac(key, seed)
        if not hmac.compare_digest(unhex(response["token"]), mac(psk, peer_nonce + local_nonce + identity + peer_id)):
            raise ProtocolError("Watch identity verification failed")
        response = exchange(2, peerAuthId=hexupper(identity), token=hexupper(mac(psk, local_nonce + peer_nonce + peer_id + identity)))
        if not response or not hmac.compare_digest(unhex(response["returnCodeMac"]), mac(psk, bytes(4))):
            raise ProtocolError("Watch authentication proof failed")
        salt = local_nonce + peer_nonce
        session = hkdf(psk, salt, b"hichain_iso_session_key")
        if pairing:
            nonce, challenge = secrets.token_bytes(12), secrets.token_bytes(16)
            encrypted = AESGCM(session).encrypt(nonce, challenge, b"hichain_iso_exchange")
            response = exchange(3, nonce=hexupper(nonce), encData=hexupper(encrypted))
            if not response:
                raise ProtocolError("Watch did not return a companion key")
            token = AESGCM(session).decrypt(unhex(response["nonce"]), unhex(response["encAuthToken"]), challenge)
        nonce = secrets.token_bytes(12)
        result = AESGCM(session).encrypt(nonce, bytes(4), b"hichain_iso_result")
        exchange(4 if pairing else 3, nonce=hexupper(nonce), encResult=hexupper(result), operationCode=operation)
        return token if pairing else hkdf(session, salt, b"hichain_return_key")

    def battery(self):
        return battery_percent(self.request(1, 8, tlv((1, b""))))

    def finish_setup(self, account, watch_name):
        capabilities = dict(self.request(1, 0x37, tlv((1, b"")))).get(1, b"")
        if len(capabilities) <= 21 or not capabilities[21] & (1 << 4):
            raise ProtocolError("Watch cannot check the existing account without a reset prompt")
        reply = dict(self.request(0x1a, 5, tlv((1, account.encode("ascii")), (3, b"\x01"))))
        judgement = reply.get(2)
        if judgement == b"\x01":
            raise AccountMismatch("The watch reported a different Huawei account. Choose Back if it asks to reset.")
        if judgement not in (b"\x00", b"\x04"):
            raise ProtocolError("The watch did not confirm that the Huawei account matches")

        if capabilities[13] & (1 << 5):
            try:
                self.request(1, 0x3e, tlv((1, b"\x01"), (2, watch_name.encode()), (3, b"\x00")), timeout=0.8)
            except TimeoutError:
                # This command is normally applied without a response.
                pass
        self.request(1, 0x35, tlv((1, b"\x01")))

    def totals(self):
        response = dict(self.request(7, 3, tlv((1, b""))))
        records = [dict(fields(value)) for tag, value in fields(response.get(0x81, b"")) if tag == 0x83]
        return {
            name: sum(int.from_bytes(record[code], "big") for record in records if code in record)
            for name, code in (("steps", 5), ("calories", 6), ("distance", 7))
            if any(code in record for record in records)
        }

    def history_pages(self, command, start, end):
        request = tlv((0x81, b""), (3, uint(start, 4)), (4, uint(end, 4)))
        response = dict(self.request(7, command, request))
        count = int.from_bytes(dict(fields(response.get(0x81, b""))).get(2, b"\0"), "big")
        for page in range(min(count, 100)):
            payload = tlv((0x81, tlv((2, uint(page, 2)))))
            reply = dict(self.request(7, command + 1, payload, timeout=2))
            container = fields(reply.get(0x81, b""))
            if int.from_bytes(dict(container).get(2, b"\xff\xff"), "big") != page:
                raise ProtocolError("Watch returned a different activity page")
            yield container

    def fitness_samples(self, day):
        start = int(datetime.combine(day, clock_time.min).timestamp())
        next_day = int(datetime.combine(day + timedelta(days=1), clock_time.min).timestamp())
        end = min(int(time.time()), next_day - 1)
        samples = {}
        for container in self.history_pages(0x0a, start, end):
            hour = int.from_bytes(dict(container).get(3, b""), "big")
            for tag, value in container:
                if tag != 0x84:
                    continue
                record = dict(fields(value))
                if 5 not in record:
                    continue
                minute = int.from_bytes(record.get(5, b""), "big")
                timestamp = hour + minute * 60
                if 0 <= minute < 60 and start <= timestamp <= end:
                    sample = fitness_sample(record.get(6, b""))
                    if sample:
                        samples.setdefault(timestamp, {}).update(sample)
        return sorted(samples.items())

    def sleep_history(self):
        now = datetime.now().astimezone()
        start = int((now - timedelta(days=7)).timestamp())
        end = int(now.timestamp())
        capabilities = dict(self.request(1, 0x37, tlv((1, b"")), timeout=3)).get(1, b"")
        if len(capabilities) > 17 and capabilities[17] & 0x80:
            return sleep_sessions(self.download_file("sequence_data", 0x16, start, end, SLEEP_DICTIONARY), start, end)

        nights = {}
        for container in self.history_pages(0x0c, start, end):
            for tag, value in container:
                if tag != 0x83:
                    continue
                item = dict(fields(value))
                stamp = item.get(5, b"")
                if len(stamp) < 6 or item.get(4) not in (b"\x06", b"\x07"):
                    continue
                begin = int.from_bytes(stamp[:4], "big")
                finish = begin + 60 * int.from_bytes(stamp[4:6], "big")
                if begin < finish and start <= begin and finish <= end:
                    night = datetime.fromtimestamp(finish).date()
                    nights.setdefault(night, set()).add((begin, finish))
        history = []
        for day in sorted(nights, reverse=True):
            intervals = sorted(nights[day])
            covered_until = seconds = 0
            for begin, finish in intervals:
                seconds += max(0, finish - max(begin, covered_until))
                covered_until = max(covered_until, finish)
            history.append({"start": intervals[0][0], "end": covered_until, "minutes": seconds // 60})
        return history

    def stress_history(self):
        settings = dict(self.request(1, 0x31, tlv((2, b"")), timeout=3)).get(2, b"")
        if not settings or not settings[0] & 4:
            return []
        end = int(time.time())
        start = end - 7 * 86400
        return stress_samples(self.download_file("rrisqi_data.bin", 0x10, start, end), start, end)

    def dictionary_reply(self, deadline, package):
        while time.monotonic() < deadline:
            service, command, response = self.read_message(deadline)
            if (service, command) == (0x34, 1):
                reply = dict(response)
                if reply.get(3) == DICTIONARY_APP and reply.get(4) == package:
                    return reply
            else:
                self.dispatch_event(service, command, response)
        raise TimeoutError("Watch dictionary did not answer")

    def skin_temperature(self, since=None):
        if self.dictionary_available is None:
            capabilities = dict(self.request(1, 0x37, tlv((1, b"")), timeout=2)).get(1, b"")
            if len(capabilities) < 4 or not capabilities[3] & 0x20:
                self.dictionary_available = False
            else:
                package = b"com.huawei.health"
                self.connection.settimeout(2)
                self.send(0x34, 1, tlv((1, b"\x01"), (2, b"\x00\x00"), (3, package), (4, DICTIONARY_APP)))
                reply = self.dictionary_reply(time.monotonic() + 2, package)
                self.dictionary_available = reply.get(1) == b"\x03" and int.from_bytes(reply.get(8, b""), "big") == 0xca
        if not self.dictionary_available:
            return []
        end = int(time.time() * 1000)
        cursor = min(end, max(end - 7 * 86400 * 1000, (since + 1) * 1000 if since else 0))
        deadline = time.monotonic() + 4
        readings = {}
        for _ in range(4):
            if cursor >= end or time.monotonic() >= deadline:
                break
            self.dictionary_sequence = self.dictionary_sequence % 65535 + 1
            payload = b"\x01" + tlv((1, b"\x01"), (2, uint(TEMPERATURE_DICTIONARY, 3)),
                                      (5, uint(cursor, 8)), (6, uint(end, 8)), (0x0d, b"\x01"))
            self.connection.settimeout(max(0.01, deadline - time.monotonic()))
            self.send(0x34, 1, tlv((1, b"\x02"), (2, uint(self.dictionary_sequence, 2)),
                                   (3, DICTIONARY_MODULE), (4, DICTIONARY_APP), (5, b"UniteDeviceManagement"),
                                   (6, b"SystemApp"), (7, payload)))
            while True:
                try:
                    reply = self.dictionary_reply(deadline, DICTIONARY_MODULE)
                except TimeoutError:
                    if readings:
                        return sorted(readings.items())
                    raise
                if reply.get(1) == b"\x02" and len(reply.get(2, b"")) == 2:
                    self.connection.settimeout(max(0.01, deadline - time.monotonic()))
                    self.send(0x34, 1, tlv((1, b"\x03"), (2, reply[2]), (3, DICTIONARY_MODULE),
                                           (4, DICTIONARY_APP), (8, uint(0xcf, 4))))
                    page = temperature_page(reply.get(7, b""), cursor, end)
                    if page is not None:
                        batch, next_cursor = page
                        readings.update(batch)
                        if next_cursor <= cursor:
                            return sorted(readings.items())
                        cursor = next_cursor
                        break
        return sorted(readings.items())

    def download_file(self, name, file_type, start=0, end=0, dictionary=None):
        name = name.encode("ascii")
        request = [(1, name), (2, uint(file_type)), (5, uint(start, 4)), (6, uint(end, 4))]
        if dictionary is not None:
            request.append((0x0c, uint(dictionary, 4)))
        init = dict(self.request(0x2c, 1, tlv(*request), timeout=4))
        file_id = init.get(3, b"")
        size = int.from_bytes(init.get(4, b""), "big")
        if (init.get(1) != name or init.get(2) != uint(file_type) or len(file_id) != 1
                or len(init.get(4, b"")) != 4 or size > 2 * 1024 * 1024):
            raise ProtocolError("Watch returned invalid file metadata")

        data = bytearray()
        try:
            if size:
                query = tlv((1, file_id), *((tag, b"") for tag in range(2, 6)))
                info = dict(self.request(0x2c, 3, query, timeout=4))
                block_size = int.from_bytes(info.get(4, b""), "big")
                if info.get(1) != file_id or not block_size:
                    raise ProtocolError("Watch returned invalid block metadata")
                encrypted = info.get(5) != b"\x01"
                deadline = time.monotonic() + 15
                while len(data) < size:
                    offset = len(data)
                    count = min(block_size, size - offset)
                    request = [(1, file_id), (2, uint(offset, 4)), (3, uint(count, 4))]
                    if dictionary is not None and file_id == b"\x16":
                        request.append((4, uint(dictionary, 4)))
                    self.connection.settimeout(4)
                    self.send(0x2c, 4, tlv(*request), encrypted)
                    while len(data) < offset + count:
                        service, command, block = self.read_message(min(deadline, time.monotonic() + 4))
                        if (service, command) != (0x2c, 5):
                            self.dispatch_event(service, command, block)
                            continue
                        if (len(block) < 7 or block[:1] != file_id
                                or int.from_bytes(block[1:5], "big") != len(data)
                                or len(data) + len(block) - 6 > offset + count):
                            raise ProtocolError("Watch returned an invalid file block")
                        data.extend(block[6:])
        finally:
            self.connection.settimeout(1)
            try:
                self.send(0x2c, 6, tlv((1, file_id), (2, b"\x01" if len(data) == size else b"\x02")))
            except OSError:
                if len(data) == size:
                    raise
        return bytes(data)

    def workout_history(self):
        end = int(time.time())
        start = end - 30 * 86400
        workouts = []
        numbers = dict(self.workout_numbers(start, end))
        for number in sorted(numbers, reverse=True)[:30]:
            payload = tlv((0x81, tlv((2, uint(number, 2)))))
            reply = dict(self.request(0x17, 8, payload, timeout=3))
            totals = workout_summary(reply.get(0x81, b""), number)
            if totals["start"] <= end and totals["end"] >= start:
                totals.update(workoutNumber=number, hasRoute=numbers[number])
                workouts.append(totals)
        return sorted(workouts, key=lambda item: item["start"], reverse=True)

    def workout_numbers(self, start, end, depth=0):
        payload = tlv((0x81, tlv((3, uint(start, 4)), (4, uint(end, 4)))))
        reply = dict(self.request(0x17, 7, payload, timeout=4))
        container = fields(reply.get(0x81, b""))
        count = int.from_bytes(dict(container).get(2, b""), "big")
        numbers = []
        for tag, item in container:
            if tag == 0x85:
                summary = dict(fields(item))
                number = summary.get(6, b"")
                if len(number) == 2:
                    numbers.append((int.from_bytes(number, "big"), summary.get(0x0e) == b"\x01"))
        if len(numbers) == count and 2 in dict(container):
            return numbers
        if depth >= 3:
            raise ProtocolError("Watch returned an incomplete workout list")
        midpoint = (start + end) // 2
        return self.workout_numbers(start, midpoint, depth + 1) + self.workout_numbers(midpoint + 1, end, depth + 1)

    def workout_route(self, workout):
        number = workout["workoutNumber"]
        # Workout numbers are reused after a watch reset. Match the saved timestamp first.
        query = tlv((0x81, tlv((2, uint(number, 2)))))
        reply = dict(self.request(0x17, 8, query, timeout=3))
        if workout_summary(reply.get(0x81, b""), number)["start"] != workout["start"]:
            raise ProtocolError("This workout is no longer available on the watch")
        settings = dict(self.request(1, 0x31, tlv((2, b"")), timeout=3)).get(2, b"")
        if not settings or not settings[0] & 8:
            raise ProtocolError("Watch does not advertise the current GPS download protocol")
        return self.download_file(f"{number}_gps.bin", 0x11)

    def notification_state(self, enabled):
        value = bytes((bool(enabled),))
        self.request(2, 4, tlv((0x81, tlv((2, value), (3, value)))))

    def notification(self, notification_id, source, title, body):
        def text(kind, value, limit):
            value = value.encode("utf-8")[:limit].decode("utf-8", errors="ignore").encode("utf-8")
            return (0x8d, tlv((0x0e, uint(kind)), (0x0f, b"\x02"), (0x10, value)))

        texts = [text(3, title or source, 72)]
        if body:
            texts.append(text(1, body, 174))
        payload = tlv((1, uint(notification_id, 2)), (2, b"\x7f"), (3, b"\x01"),
                      (0x84, tlv((0x8c, tlv(*texts)))), (0x11, b"org.omarchy.desktop"))
        self.request(2, 1, payload, timeout=4)


def battery_percent(response):
    value = dict(response).get(1, b"")
    if len(value) != 1 or value[0] > 100:
        raise ProtocolError("Watch did not return a valid battery level")
    return value[0]


def sleep_sessions(data, start, end):
    if not data:
        return []
    if len(data) < 32:
        raise ProtocolError("Watch returned a truncated TruSleep file")
    _, dictionary, file_type, _ = struct.unpack_from(">IIHH", data)
    if dictionary != SLEEP_DICTIONARY or file_type == 2:
        raise ProtocolError("Watch returned an unsupported TruSleep file")
    stages = {1: "light", 2: "rem", 3: "deep", 4: "awake", 5: "nap"}
    sessions = {}
    offset = 32
    while offset + 32 <= len(data):
        begin, finish, version, summary_type, summary_size, detail_size = struct.unpack_from(">IIBBHI", data, offset)
        offset += 32
        detail_start = offset + summary_size
        record_end = detail_start + detail_size
        if record_end > len(data):
            raise ProtocolError("Watch returned a truncated TruSleep record")
        summary = data[offset:detail_start]
        detail = data[detail_start:record_end]
        offset = record_end
        if version != 1 or summary_type != 2 or detail_size % 8 or not (0 < begin < finish and start <= finish <= end):
            continue
        minutes = {stage: 0 for stage in stages.values()}
        for duration, stage in struct.iter_unpack("<IB3x", detail):
            if 0 < duration <= 86400 and duration % 60 == 0 and stage in stages:
                minutes[stages[stage]] += duration // 60
        asleep = sum(value for stage, value in minutes.items() if stage != "awake")
        if not 0 < asleep <= 1440:
            continue
        record = {"start": begin, "end": finish, "minutes": asleep, "stages": minutes}
        for tag, value in fields(summary):
            if tag < 0x80:
                continue
            summary_tags = {}
            for child, entry in fields(value):
                if child >= 0x80:
                    parts = dict(fields(entry))
                    key = int.from_bytes(parts.get(3, b""), "big")
                    if parts.get(4) in (b"\x01", b"\x02", b"\x03", b"\x04") and 0 < len(parts.get(5, b"")) <= 8:
                        summary_tags[key] = int.from_bytes(parts[5], "big")
            if 700013786 in summary_tags and 0 <= summary_tags.get(700013245, -1) <= 100:
                record["score"] = summary_tags[700013245]
            wake = summary_tags.get(700013156, 0)
            if begin < wake <= finish:
                record["end"] = wake
            for key, field, low, high in (
                (700013886, "sleepBreathRate", 1, 80),
                (700013646, "sleepBreathMin", 1, 80),
                (700013492, "sleepBreathMax", 1, 80),
                (700013759, "sleepBreathingIndex", 0, 100),
            ):
                value = summary_tags.get(key)
                if value is not None and low <= value <= high:
                    record[field] = value
        sessions[(begin, finish)] = record
    if offset != len(data):
        raise ProtocolError("Watch returned an incomplete TruSleep record header")
    return sorted(sessions.values(), key=lambda item: item["end"], reverse=True)


def stress_samples(data, start, end):
    if not data:
        return []
    if len(data) < 48 or struct.unpack_from(">H", data, 10)[0] != 3 or (len(data) - 48) % 66:
        raise ProtocolError("Watch returned an unsupported stress file")
    samples = {}
    for offset in range(48, len(data), 66):
        begin, finish, score = struct.unpack_from(">II4xB", data, offset)
        if start <= begin <= finish <= end and 1 <= score <= 100:
            samples[begin] = score
    return sorted(samples.items())


def temperature_page(payload, start, end):
    if not payload.startswith(b"\x01"):
        return None
    page = dict(fields(payload[1:]))
    if int.from_bytes(page.get(2, b""), "big") != TEMPERATURE_DICTIONARY:
        return None
    records = []
    cursor = start
    for tag, values in fields(page.get(0x83, b"")):
        if tag != 0x84:
            continue
        entry = dict(fields(values))
        stamp = int.from_bytes(entry.get(5, b""), "big")
        if not start <= stamp <= end:
            continue
        cursor = max(cursor, stamp + 1, int.from_bytes(entry.get(6, b""), "big") + 1,
                     int.from_bytes(entry.get(0x0c, b""), "big") + 1)
        for child, raw in fields(entry.get(0x87, b"")):
            if child != 0x88:
                continue
            value = dict(fields(raw))
            if int.from_bytes(value.get(9, b""), "big") == 400012430 and len(value.get(10, b"")) == 8:
                degrees = struct.unpack(">d", value[10])[0]
                if 20 <= degrees <= 42:
                    records.append((stamp // 1000, round(degrees, 2)))
    return records, cursor


def workout_summary(payload, number):
    tags = dict(fields(payload))

    def unsigned(tag):
        value = tags.get(tag, b"")
        if 0 < len(value) <= 4 and value != b"\xff" * len(value):
            return int.from_bytes(value, "big")
        return None

    start, end = unsigned(4), unsigned(5)
    if unsigned(2) != number or not start or end is None or end < start:
        raise ProtocolError("Watch returned an invalid workout summary")
    workout = {"start": start, "end": end, "seconds": unsigned(0x12) or unsigned(9) or end - start}
    for name, tag in (("type", 0x14), ("distance", 7), ("calories", 6), ("steps", 8)):
        value = unsigned(tag)
        if value is not None:
            workout[name] = value

    for name, tag in (("trainingLoad", 0x0d), ("recoveryMinutes", 0x11)):
        value = unsigned(tag)
        if value:
            workout[name] = value
    for name, tag in (("aerobicEffect", 0x0e), ("anaerobicEffect", 0x20)):
        value = unsigned(tag)
        if value is not None and 0 < value <= 50:
            workout[name] = value / 10
    for name, tag in (("elevationGain", 0x0b), ("elevationLoss", 0x1b)):
        value = tags.get(tag, b"")
        if len(value) == 4 and value != b"\xff" * 4:
            workout[name] = abs(int.from_bytes(value, "big", signed=True)) / 10
    heart = tags.get(0x0c, b"")
    for name, value in zip(("lowestHeartRate", "peakHeartRate"), heart[:2]):
        if 20 <= value <= 250:
            workout[name] = value
    return workout


def fitness_sample(data):
    if not data or (data[0] & 128 and len(data) < 2):
        return {}
    first = data[0]
    second = data[1] if first & 128 else 0
    offset = 2 if first & 128 else 1
    result = {}
    activity = {1: "steps", 2: "calories", 3: "distance"}
    for bit in range(7):
        if first & (1 << bit):
            size = 1 if bit in (5, 6) else 2
            if len(data) < offset + size:
                return {}
            if bit in activity:
                value = int.from_bytes(data[offset:offset + size], "big")
                if value != 0xffff:
                    result[activity[bit]] = value
            if bit == 6 and 20 <= data[offset] <= 250:
                result["heartRate"] = data[offset]
            offset += size
    if second & 1 and len(data) > offset and 1 <= data[offset] <= 100:
        result["oxygen"] = data[offset]
    return result
