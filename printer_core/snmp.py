# SPDX-License-Identifier: AGPL-3.0-or-later
"""Minimal SNMPv1 GET codec and explicit unicast transport, no device discovery."""
import ipaddress
import secrets
import socket
from .models import ServiceError
from .protocol import parse_identity

CTRL_OID = (1,3,6,1,4,1,1248,1,2,2,44,1,1,2,1)
ID_OID = (1,3,6,1,4,1,2699,1,2,1,2,1,1,3,1)

def tlv(tag, content):
    n = len(content)
    size = bytes([n]) if n < 128 else n.to_bytes((n.bit_length()+7)//8,"big")
    if n >= 128:
        size = bytes([0x80 | len(size)]) + size
    return bytes([tag]) + size + content

def integer(n):
    if n < 0:
        raise ValueError("Negative integer unsupported")
    return tlv(2,n.to_bytes(max(1,(n.bit_length()+8)//8),"big"))

def base128(n):
    if n < 0:
        raise ValueError("Negative OID arc")
    b = [n & 127]
    while n > 127:
        n >>= 7
        b.append((n & 127) | 128)
    return bytes(reversed(b))

def oid_value(oid):
    if len(oid)<2 or oid[0] not in (0,1,2) or (oid[0]<2 and not 0<=oid[1]<40):
        raise ValueError("Invalid OID")
    return b"".join(base128(x) for x in (oid[0]*40+oid[1], *oid[2:]))

def encode_get(oid, community, request_id):
    vb = tlv(48,tlv(6,oid_value(oid))+tlv(5,b""))
    pdu = tlv(160,integer(request_id)+integer(0)+integer(0)+tlv(48,vb))
    return tlv(48,integer(0)+tlv(4,community)+pdu)

class Reader:
    def __init__(self,data):
        self.data,self.pos=data,0
    def take(self,tag):
        if self.pos+2>len(self.data):
            raise ServiceError("Ucięta odpowiedź SNMP.")
        t,n=self.data[self.pos:self.pos+2];self.pos+=2
        if n&128:
            k=n&127
            if not 1<=k<=4 or self.pos+k>len(self.data):
                raise ServiceError("Nieprawidłowa długość SNMP.")
            n=int.from_bytes(self.data[self.pos:self.pos+k],"big");self.pos+=k
        end=self.pos+n
        if t!=tag or end>len(self.data):
            raise ServiceError("Nieprawidłowa odpowiedź SNMP.")
        result=self.data[self.pos:end];self.pos=end
        return result
    def number(self):
        val=self.take(2)
        if not val or len(val)>5:
            raise ServiceError("Nieprawidłowa liczba SNMP.")
        return int.from_bytes(val,"big",signed=True)
    def done(self):
        if self.pos!=len(self.data):
            raise ServiceError("Nadmiarowe dane w odpowiedzi SNMP.")

def decode_response(data, oid, community, request_id):
    root=Reader(data); msg=Reader(root.take(48));root.done()
    if msg.number()!=0 or msg.take(4)!=community:
        raise ServiceError("Odpowiedź SNMP z innej sesji.")
    pdu=Reader(msg.take(162));msg.done()
    if pdu.number()!=request_id:
        raise ServiceError("Nieprawidłowy identyfikator odpowiedzi SNMP.")
    error,index=pdu.number(),pdu.number()
    if error or index:
        raise ServiceError(f"Drukarka odmówiła żądania SNMP (status {error}).")
    vbs=Reader(pdu.take(48)); pdu.done()
    vb=Reader(vbs.take(48));vbs.done()
    if vb.take(6)!=oid_value(oid):
        raise ServiceError("Odpowiedź SNMP dla innego polecenia.")
    value=vb.take(4);vb.done()
    return value

class SnmpTransport:
    simulated=False
    def __init__(self, address, community="public", timeout=5.0):
        ip=ipaddress.IPv4Address(address)
        if not ip.is_private or ip.is_multicast or ip.is_unspecified or ip.is_loopback or ip.is_reserved:
            raise ServiceError("Podaj adres IPv4 własnej lokalnej drukarki.")
        self.address=str(ip)
        self.community=community.encode("ascii")
        if not self.community or len(self.community)>128:
            raise ServiceError("Nieprawidłowa nazwa community.")
        self.timeout=timeout

    def _get(self, oid):
        rid=secrets.randbelow(2**30)+1
        packet=encode_get(oid,self.community,rid)
        try:
            with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
                sock.settimeout(self.timeout);sock.connect((self.address,161))
                sock.send(packet)
                reply=sock.recv(65535)
        except OSError as exc:
            raise ServiceError("Brak odpowiedzi lokalnej drukarki SNMP.") from exc
        return decode_response(reply,oid,self.community,rid)

    def identify(self):
        self.last_identity_response=None
        self.last_identity_response=self._get(ID_OID)
        return parse_identity(self.last_identity_response)
    def exchange(self,frame):
        return self._get(CTRL_OID+tuple(frame))
    def close(self):
        pass
