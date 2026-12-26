# Use mediaman from Claude

![You ask in the chat, Claude asks mediaman at your address, and mediaman does it. Deleting takes two steps: Claude shows what would go, and it goes once you say yes.](images/claude.svg)

## Connect

1. Open mediaman to the internet over [https](https.md). Claude connects from Anthropic's servers, so a home-network address does not work.
2. In mediaman, set **Web address** under Settings → General & Schedule to that address, such as `https://mediaman.example.com`, with nothing after it.
3. In mediaman, open Profile → **Connect Claude**. You have ten minutes to connect one Claude; an admin may be asked for their passkey first.
4. On [claude.ai](https://claude.ai), open Settings → Connectors → Add custom connector and paste `https://mediaman.example.com/mcp`.
5. Claude brings you back to mediaman. Check the account, then allow it with your passkey, or with your password if you have no passkey.

mediaman then emails you, if it can send email and has your address.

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

It cannot reach settings, users or library scans.

## Disconnect

Profile → Connected apps → **Revoke**. Changing your password ends every connection too. So does making a viewer an admin: they connect their Claude again.

## It does not connect

| You see | Do this |
|---|---|
| "Stopped. Nothing was connected." | Press Profile → Connect Claude, then try again within ten minutes |
| 404 | Set Web address: https, with no path |
| 421 | The proxy changes the `Host` header, or Web address is another name |
| Sign-in fails | The proxy must pass `/mcp`, `/oauth/*` and `/.well-known/oauth-*`, with the `Authorization` header |
