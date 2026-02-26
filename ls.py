with open("config.yaml", "rb") as f:
    raw = f.read(100)
print(raw[:50])