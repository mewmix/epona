"""Local Ethereum library workflows. They use no providers or external accounts."""
ETHEREUM_WORKLOADS = (
    "ethereum-ape-calldata", "ethereum-web3-codec", "ethereum-eth-abi",
    "ethereum-rlp", "ethereum-checksum", "ethereum-keccak", "ethereum-sign-recover",
)


def setup(name):
    if name in ("ethereum-ape-calldata", "ethereum-web3-codec", "ethereum-eth-abi"):
        types = ["uint256", "bytes", "string"]
        values = [2**200 + 11, b"fixture" * 41, "渋谷 café"]
        if name == "ethereum-ape-calldata":
            import ape
            from ethpm_types.abi import MethodABI

            codec = ape.networks.ethereum
            method = MethodABI.model_validate({
                "type": "function", "name": "record",
                "inputs": [{"name": key, "type": kind}
                           for key, kind in zip(("value", "payload", "label"), types, strict=True)],
                "outputs": [],
            })

            def round_trip():
                return codec.decode_calldata(method, codec.encode_calldata(method, *values))

            assert tuple(round_trip().values()) == tuple(values)
            return round_trip, ()
        if name == "ethereum-web3-codec":
            from web3 import Web3

            codec = Web3().codec
            encode, decode = codec.encode, codec.decode
        else:
            from eth_abi import decode, encode

        def round_trip():
            return decode(types, encode(types, values))

        assert round_trip() == tuple(values)
        return round_trip, ()

    if name == "ethereum-rlp":
        import rlp

        assert rlp.encode([b"cat", b"dog"]).hex() == "c88363617483646f67"
        payload = [b"", [b"cat", b"dog"], bytes(range(256))]

        def round_trip():
            return rlp.decode(rlp.encode(payload))

        assert round_trip() == payload
        return round_trip, ()

    if name == "ethereum-checksum":
        from eth_utils import to_checksum_address

        value = "0x52908400098527886e0f7030069857d2e4169ee7"
        assert to_checksum_address(value) == "0x52908400098527886E0F7030069857D2E4169EE7"
        return to_checksum_address, (value,)

    if name == "ethereum-keccak":
        from eth_utils import keccak

        assert keccak(b"").hex() == "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"
        return keccak, (bytes(range(256)) * 16,)

    if name == "ethereum-sign-recover":
        from eth_account import Account
        from eth_account.messages import encode_defunct
        from eth_keys import keys

        # The public secp256k1 generator fixture uses scalar one.
        fixture = (1).to_bytes(32, "big")
        expected = "0x7E5F4552091A69125d5DfCb7b8C2659029395Bdf"
        message = encode_defunct(text="Epona local benchmark fixture")
        assert type(keys.PrivateKey(fixture).backend).__name__ == "CoinCurveECCBackend"
        assert Account.from_key(fixture).address == expected

        def sign_and_recover():
            signature = Account.sign_message(message, fixture).signature
            recovered = Account.recover_message(message, signature=signature)
            return recovered, bytes(signature)

        assert sign_and_recover()[0] == expected
        return sign_and_recover, ()
    raise ValueError(f"Unknown Ethereum workload {name!r}")
