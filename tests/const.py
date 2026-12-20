"""Shared test constants. The RSA key is a throw-away test key."""

DEVICE_KEY_PEM = """-----BEGIN RSA PRIVATE KEY-----
MIIEpAIBAAKCAQEA1aFxmmh1lpib6Xk+Nlt4AwU2cwuSYle0Ll7+mTTVN2NkA+Z8
Vc+ejbXLUE6cB7Ec6PP70pv9DNKmCmQIG3qHwfCvfp+JhhHo4n4NvrWELnvDnC9c
q3tktzy/owqeOHr+imRGheIKf5uCO4ZK8yirXYrnmhTR4Yi/b/Pz6uiSpihNe5hh
h80+R2iUWskG39/3VfM2viTnKY8Nu7iUMHu7Gx69Po6Bfrywx6ylFAwLE3owWaFH
ekwa8xV83H/qU0OJ2kVR1lxQ9rDC0xCLuZDCLL8o2Sd5JdZ1EYdRIh0JryBr/bW7
ntzVhbobw9apJOVy3nM39qT+6ptlDOv5i4+bEwIDAQABAoIBABXreVEbG8mmggTs
RFZmf0NsEwCt9MizcBD7/UqyEZib0aTWzvYtFfs7Zo+oaTke0rUSZ8nd6JKawJ+7
UNuk8G4VaKRo8T748nje70EcteHhIBqT/4G26QgmKxGrIr3v3NNNY7EUFvit96hs
6J7XkvHHsWjtbvWhxubRVLtLPtTeiMa6KCmBopcsqR6TmUT4Wj6qcXT4wjVqlbMD
+AGN1JDBpKnPDUmzlx0B7HSN71E2anY2FA9sNZwlwLSvTmW5q87k+CvpFRlA2NAP
db0VfbosxG2YuKCF1EBLdfqxaZpxxhKi2itXkXuDIFlC64ugFiwxc1M66BDmg4sc
Tp1BoxkCgYEA8BsYbRWp+actmmMltBQ8r4FhWXVitYPuwIM+8+aVEscH99+LDkR6
XTe0n1bu0kTI+Q50SM0Xc0zg24aYXDdCYzbZto5ngdrAdQd5g6oxJ3w8eJp0HKYS
rmYV8+4/dGujBc+1jvehimKMsUfXjbCVMVcFcdjOiti+olNuu0eeBGsCgYEA48Wx
FozVFpGaHt3uvtWz3u2wS+YrM9ROu5maiV6snZvJDf2y8qzpJ7PKgu6SKHNpQe3n
Qn9vgmwnijEIk9Zyzo+/KsogSMlKlXIxG340a9t9z8WYV6LKY8dgwVbWNI2KSPvO
/uexlTfTe0IjqVuLSnIa5TZw5B3LTswmK03jrfkCgYEAgtKAkI8JOdl443G6DVAp
cIbR/+gRjE0CPSpFlqa/+qcvFENchL2S3k+HvnmjTjXkOq9BdJkqecwdh/7h7Py+
00gDf5A/nWUPD7Su5KpKdfUfDac6NJHYA+XjeDELqecrv/LYPbl27uubNMysCat4
3pVHhixW/RfzZoaHAsuWsVkCgYEAnUBZOJZWb1RqsTDLqZjkq94xvtTTst661K4B
kSF5zv5E2pHyv7Q87BomkCqhYaf8XXYgGTreA48j5TZhE6AUdyOq+aG+lEHUakUC
PlbtXiGVRKLIwIg1bpmx5QlMrc+iTyz6BeZ0Je765LgO4te+3NDWXLUvT256dJZh
K7iEnhECgYBvMlNDY439hse77buLWjgj8oFzNEArhyzczE9OjrZvb/pKSIg5T2yL
EI9vFQQaNAfmKSDaNpzVMNvSHldPZV6yAtB+O2MhQKwyPTx5MUmkw7Pfc3m/RsLh
On4xAFKsrIjf/YI0Wz4UIxG5gdYFiPhOHLqDX+yV+Hcd3MQt8BlybA==
-----END RSA PRIVATE KEY-----
"""

ADP_TOKEN = "ADPTOKEN"
ASIN = "B0TESTBK01"
CUSTOMER_ID = "amzn1.account.TESTCUSTOMER"

# Signature for GET <sidecar path> with an empty body at 2026-12-20T12:00:00.123456Z,
# cross-checked once against the ``audible`` package's own signer.
GOLDEN_SIGNATURE = "E1LruiO9kr4seNYpfakuUet8hAllkeUAIf9GlckKxjrIUIqG4Gb7vOp7nqtKemYjmGs7oXjtPupEZiMQHWseev8VszRK4+4+P/uJJy5uimraiR0d0QFQQIlDrjT77C38clK6aVs/dMMuXe1jzY4O77tdAUpxZZsF20qClr8O3IvXf0a36+18+GVjSwHgO49hlF9zMm8SQKqTRqHW+wP7dIybBUsemHYna+RItqTWl1bxm+QZqHjU4Jxl/Px2o/AQmZhNKOLMe1N/57+foEGUc1fIc1Embs8O26kTPHz9yctN+hkDdOaaSG+cBRwDKK3yi7U4rFKSEbov66s6OdsulA==:2026-12-20T12:00:00.123456+00:00Z"

SIDECAR = "https://cde-ta-g7g.amazon.com/FionaCDEServiceEngine/sidecar"
SIDECAR_GET = f"{SIDECAR}?type=AUDI&key={ASIN}"

REGISTER_RESPONSE = {
    "response": {
        "success": {
            "tokens": {
                "mac_dms": {
                    "adp_token": ADP_TOKEN,
                    "device_private_key": DEVICE_KEY_PEM,
                },
                "bearer": {
                    "access_token": "Atna|ACCESS",
                    "refresh_token": "Atnr|REFRESH",
                    "expires_in": "3600",
                },
            },
            "extensions": {
                "device_info": {"device_name": "Home Assistant Kindle Sync"},
                "customer_info": {"user_id": CUSTOMER_ID, "name": "Test User"},
            },
        }
    }
}

LAST_HEARD_RESPONSE = {
    "payload": {
        "records": [
            {
                "type": "audible.last_heard",
                "guid": "_LATEST_",
                "startPosition": "37716092",
                "creationTime": "2026-12-20T10:00:00Z",
            }
        ]
    }
}
