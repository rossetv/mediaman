# Use mediaman from Claude

![You ask in the chat, Claude asks mediaman at your address, and mediaman does it. Deleting takes two steps: Claude shows what would go, and it goes once you say yes.](images/claude.svg)

## Connect

1. Open mediaman to the internet over [https](https.md). Claude connects from Anthropic's servers, so a home-network address does not work.
2. In mediaman, set **Web address** under Settings → General & Schedule to that address, such as `https://mediaman.example.com`, with nothing after it.
3. On [claude.ai](https://claude.ai), open Settings → Connectors → Add custom connector and paste `https://mediaman.example.com/mcp`.
4. Sign in to mediaman and press **Allow**.

Claude's menus move; [Anthropic's guide](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp) has the current ones.

## What you can ask

| | Viewer | Admin |
|---|---|---|
| "What's new?" "What should I watch tonight?" | ✓ | ✓ |
| "Get the new Dune film." "How is it coming along?" | ✓ | ✓ |
| "Play it on the living room TV." | ✓ | ✓ |
| "What did I watch last week?" | ✓ | ✓ |
| "What did everyone watch?" | | ✓ |
| "What can I free up?" "Keep this one for good." "Delete that." | | ✓ |

It cannot reach settings, users or library scans. After 3 deletions in a day, it sends you a link to enter your password again.

## Disconnect

Profile → Connected apps → **Revoke**. Changing your password ends every connection too.

## It does not connect

| You see | Do this |
|---|---|
| 404 | Set Web address: https, with no path |
| 421 | The proxy changes the `Host` header, or Web address is another name |
| Sign-in fails | The proxy must pass `/mcp`, `/oauth/*` and `/.well-known/oauth-*`, with the `Authorization` header |
