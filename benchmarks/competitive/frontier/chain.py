"""Additional public Ethereum transactions and conformance controls."""
CASES = dict(rpc=48, evm=3, nested=64, typed=48, signed=48, rlp=128,
             python=8, coincurve=64, openssl=256, malformed=32)
KEY = b"\x11" * 32  # public fixture, no funds or external provider


def setup(name):
    from eth_hash.auto import keccak
    from hexbytes import HexBytes
    from eth_account import Account
    from eth_keys import keys
    import eth_abi
    import rlp

    message = keccak(b"frontier")
    if name in ("python","coincurve"):
        from eth_keys.backends import CoinCurveECCBackend, NativeECCBackend
        backend = (NativeECCBackend if name == "python" else CoinCurveECCBackend)()
        key = keys.PrivateKey(KEY, backend=backend)

        def ecc():
            public = backend.private_key_to_public_key(key)
            signature = backend.ecdsa_sign(message, key)
            assert backend.ecdsa_verify(message, signature, public)
            assert not backend.ecdsa_verify(keccak(b"wrong"), signature, public)
            assert backend.ecdsa_recover(message, signature) == public
            return public.to_bytes(), signature.to_bytes()
        return ecc
    if name == "openssl":
        from cryptography.hazmat.primitives import hashes

        def sha():
            h = hashes.Hash(hashes.SHA256())
            h.update(message*128)
            return h.finalize()
        return sha
    if name == "signed":
        tx = dict(nonce=0,gasPrice=10**9,gas=21000,to="0x"+"22"*20,value=123,chainId=1337)

        def sign():
            signed = Account.sign_transaction(tx,KEY)
            assert keccak(signed.raw_transaction) == signed.hash
            return HexBytes(signed.raw_transaction).hex(),Account.recover_transaction(signed.raw_transaction)
        return sign
    if name == "typed":
        from eth_account.messages import encode_typed_data

        def eip712():
            payload = encode_typed_data({"chainId":1337,"name":"Fixture"},
                                        {"Order":[{"name":"size","type":"uint256"}]}, {"size":123})
            signed = Account.sign_message(payload,KEY)
            return signed.message_hash.hex(),signed.signature.hex(),Account.recover_message(payload,signature=signed.signature)
        return eip712
    if name == "rlp":
        from eth_rlp import HashableRLP

        class Transfer(HashableRLP):
            fields = (("nonce",rlp.sedes.big_endian_int),("to",rlp.sedes.binary),
                      ("value",rlp.sedes.big_endian_int))

        return lambda: Transfer.from_bytes(rlp.encode(Transfer(1,KEY[:20],123))).hash().hex()
    if name == "nested":
        types = ["(uint256,uint256[])[]"]
        args = [[(i,[1,2,3,4]) for i in range(12)]]
        return lambda: eth_abi.decode(types,eth_abi.encode(types,args))
    if name == "malformed":
        def invalid():
            errors = []
            for fn in (lambda: keys.Signature(b"x"), lambda: eth_abi.decode(["uint256"],b"x"),
                       lambda: rlp.decode(b"\x82x"),lambda: Account.recover_transaction(b"\x01")):
                try:
                    errors.append(("returned", fn()))
                except Exception as exc:
                    errors.append(type(exc).__name__)
            assert errors[0] == "ValidationError" and errors[2:] == ["DecodingError", "DecodingError"]
            return errors
        return invalid
    if name == "rpc":
        from web3 import Web3
        from web3.providers import BaseProvider

        class Local(BaseProvider):
            def make_request(self, method, params):
                value = {"eth_chainId":"0x539","eth_call":"0x"+f"{123:064x}",
                         "eth_getBalance":"0x7b","eth_getCode":"0x6000"}[method]
                return {"jsonrpc":"2.0","id":1,"result":value}

        web3 = Web3(Local())
        address = "0x"+"22"*20
        contract = web3.eth.contract(address=address,abi=[dict(
            type="function",name="value",inputs=[],outputs=[dict(type="uint256",name="")],stateMutability="view")])

        def process():
            method = contract.functions.value()
            tx = method.build_transaction(dict(gas=50000,gasPrice=100,nonce=0,chainId=1337))
            return method.call(),web3.eth.get_balance(address),tx["data"]
        return process
    if name == "evm":
        from eth_tester import EthereumTester, PyEVMBackend
        tester = EthereumTester(PyEVMBackend())
        a,b = tester.get_accounts()[:2]

        def transfer():
            snapshot = tester.take_snapshot()
            try:
                txid = tester.send_transaction({"from":a,"to":b,"value":42,"gas":21000})
                receipt = tester.get_transaction_receipt(txid)
                return tester.get_balance(b),receipt["status"],receipt["gas_used"]
            finally:
                tester.revert_to_snapshot(snapshot)
        return transfer
    raise KeyError(name)


if __name__ == "__main__":
    from eth_hash.auto import keccak
    from eth_keys import keys
    from cryptography.hazmat.backends.openssl import backend
    from eth_abi import encode, decode
    from eth_account.messages import encode_typed_data
    from eth_account import Account
    import json
    import rlp

    assert keccak(b"").hex() == "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"
    assert setup("python")() == setup("coincurve")()
    info = dict(keccak=keccak.hasher.__module__, ecc=type(keys.PrivateKey(KEY).backend).__name__,
                openssl_version=backend.openssl_version_text(),
                modules=[f.__module__+"."+f.__qualname__ for f in
                         (encode,decode,rlp.encode,rlp.decode,encode_typed_data,Account.sign_transaction)])
    for name in CASES:
        info[name] = repr(setup(name)())
    print(json.dumps(info, indent=2))
