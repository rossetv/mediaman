# Privacy

![Your films, passwords, Plex token and secret key stay at home, and Plex keeps no history of what you watch in mediaman. An AI, email and Chromecast each send something out, but only once you turn them on. TMDB, TVmaze, XEM and your indexers are asked about titles.](images/privacy.svg)

While a film or an episode plays, mediaman tells Plex only that it is playing or paused, so it shows in Plex's Now Playing. Plex is never told your place: its watched marks, resume places and history stay as they were.

## The AI

Only with an API key, and only to the provider you choose. Your account's name is never sent.

| When | What is sent |
|---|---|
| It makes your picks | what you played, your recent picks, and your Plex stars if you own the server and linked it |
| You ask it something | your question |
| **Use my history** is on (your Profile) | also your searches, ratings and requests, and how your plays went |
| It makes the picks everyone sees | nothing about anyone |

To hold it back: each person gets 20 questions a day, everyone together 100 calls, and a month stops at $200. Change these in Settings → AI; 0 questions turns asking off, and a budget of 0 takes the cap away. **AI recommendations**, under Settings → AI, turns picks off.

## Chromecast

Off until an admin turns it on. Then:

- Google's Cast script runs inside mediaman with the signed-in person's powers. On the home page and watch pages it loads as a player opens, when someone opens Play on, or to find a title already on the TV. It is never on the page while Settings or Profile is open: where it had loaded, opening either loads the page afresh without it.
- Google sees that person's internet address and mediaman's.
- The TV gets the film's title and a ticket for that one film, never a sign-in.

AirPlay and paired TVs use none of this.

## Trailers

They play from youtube-nocookie.com. **Play trailers on hover**, in a preview's More menu, stops them starting by themselves in that browser.

## Hosts to allow

Behind a filtering proxy:

| For | Host |
|---|---|
| Plex sign-in | `plex.tv` |
| Titles and posters | `api.themoviedb.org`, `image.tmdb.org`, `m.media-amazon.com`, `images.amazon.com` |
| Episodes and numbering | `api.tvmaze.com`, `thexem.info`, `raw.githubusercontent.com` |
| Downloads | your indexers, and the hosts their NZB links point at |
| If you use them | `www.omdbapi.com`, `api.openai.com`, `api.anthropic.com`, `api.mailgun.net` or `api.eu.mailgun.net`, `email.<region>.amazonaws.com` |

With `HTTPS_PROXY` set, list Plex and NZBGet in `NO_PROXY`. SMTP always connects directly.
