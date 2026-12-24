"""Everything an agent needs to play over the loopback bridge.

``client``  the bridge as plain function calls (standard library only)
``view``    one decision as short text
``mcp``     the same calls as MCP tools, for any harness (``pokegent mcp``)
``model``   one text completion from an OpenAI-compatible or Anthropic endpoint
``player``  the built-in loop: view -> model -> act
``play``    ``pokegent play``: set up, resume and run the game in one command
"""
