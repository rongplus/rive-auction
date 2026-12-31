"""Fixed QR version 4-L, byte mode, mask 0. Addresses up to 78 ASCII bytes."""

from functools import lru_cache


def multiply(a, b):
    value = 0
    while b:
        if b & 1:
            value ^= a
        a <<= 1
        if a & 256:
            a ^= 0x11D
        b >>= 1
    return value


def codewords(payload):
    bits = "0100" + format(len(payload), "08b") + "".join(format(x, "08b") for x in payload) + "0000"
    data = [int(bits[i : i + 8], 2) for i in range(0, len(bits), 8)]
    data.extend(([236, 17] * 40)[: 80 - len(data)])
    generator = [1]
    root = 1
    for _ in range(20):
        nxt = [0] * (len(generator) + 1)
        for i, x in enumerate(generator):
            nxt[i] ^= x
            nxt[i + 1] ^= multiply(x, root)
        generator = nxt
        root = multiply(root, 2)
    parity = [0] * 20
    for value in data:
        lead = value ^ parity[0]
        parity = [x ^ multiply(lead, y) for x, y in zip(parity[1:] + [0], generator[1:])]
    return data + parity


@lru_cache(maxsize=256)
def svg(url):
    payload = url.encode("ascii")
    if len(payload) > 78:
        raise ValueError("二维码网址过长")
    size = 33
    grid = [[None] * size for _ in range(size)]
    for i in range(size):
        grid[6][i] = grid[i][6] = i % 2 == 0
    for cx, cy in ((3, 3), (29, 3), (3, 29), (26, 26)):
        radius = 2 if cx == cy == 26 else 4
        for j in range(-radius, radius + 1):
            for i in range(-radius, radius + 1):
                x, y = cx + i, cy + j
                if 0 <= x < size and 0 <= y < size:
                    grid[y][x] = max(abs(i), abs(j)) not in ((1,) if radius == 2 else (2, 4))
    for i in range(15):
        flag = (0x77C4 >> i) & 1
        x, y = (
            [(8, j) for j in range(6)] + [(8, 7), (8, 8), (7, 8)] + [(j, 8) for j in range(5, -1, -1)]
        )[i]
        grid[y][x] = flag
        if i < 8:
            grid[8][32 - i] = flag
        else:
            grid[18 + i][8] = flag
    grid[25][8] = 1
    bits = iter("".join(format(n, "08b") for n in codewords(payload)) + "0000000")
    up = True
    for right in range(32, 0, -2):
        if right <= 6:
            right -= 1
        for y in range(32, -1, -1) if up else range(33):
            for x in (right, right - 1):
                if grid[y][x] is None:
                    grid[y][x] = int(next(bits)) ^ ((x + y) % 2 == 0)
        up = not up
    path = "".join(
        f"M{x + 4} {y + 4}h1v1h-1z" for y, row in enumerate(grid) for x, v in enumerate(row) if v
    )
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 41 41" shape-rendering="crispEdges"><rect width="41" height="41" fill="white"/><path d="{path}"/></svg>'.encode()
