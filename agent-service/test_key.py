import anthropic

client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY

# 1. Cheap model
r = client.messages.create(
    model="claude-haiku-5-5", max_tokens=50,
    messages=[{"role": "user", "content": "Reply with OK."}],
)
print("Haiku:", r.content[0].text, r.usage)

# 2. Agent model
r = client.messages.create(
    model="claude-sonnet-5-5", max_tokens=50,
    messages=[{"role": "user", "content": "Reply with OK."}],
)
print("Sonnet:", r.content[0].text, r.usage)

# 3. Web search tool
r = client.messages.create(
    model="claude-sonnet-5-5", max_tokens=1024,
    tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 1}],
    messages=[{"role": "user", "content": "Find the assembled dimensions of the Intex 28273 pool."}],
)
print("Search:", [block.type for block in r.content], r.usage)