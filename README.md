# mpd-dynamic - Dynamic playlists for MPD using Spotify and ListenBrainz

This script will auto-complete your MPD playlist using track recommendations from ListenBrainz (similar artists, via MusicBrainz ids; free, no API key). The LastFM feed was removed because `artist.getSimilar` now requires a LastFM Pro subscription. Spotify recommendations are currently disabled.

## Installation

```
pip install https://github.com/pauleve/mpd-dynamic/archive/main.zip
```

## Configuration

You will need to register your app at Spotify [Development Dashboard](https://developer.spotify.com/dashboard/applications) to get the credentials necessary to make authorized calls (a client id and client secret).

Then, create a file `~/.config/mpd_dynamicrc`:
```cfg
[spotify]
id = xxxx
secret = xxx
# limit: number of results to fetch from spotify to find matching local files (increase if your library is small)
limit = 30
market = FR
# market is optional, see https://en.wikipedia.org/wiki/ISO_3166-1_alpha-2
weight = 2
# at most weight/total_weight of added tracks will come from Spotify

[mpd]
host = localhost
port = 6600
password = music
# password is optional

[playlist]
# threshold: if the remaining number of tracks is less than threshold, it will trigger recommendations
# extend: how many recommended tracks to add when there is less than {threshold} tracks in the playlist
threshold = 10
extend = 3
```

### Artist blacklist

Artists to blacklist have to be specified in the `~/.config/mpd_dynamic-blacklist.txt` file, with one artist per line.
The content of the file is regularly reloaded, so there is no need to restart
the program.

## Usage

Simply launch the command
```
mpd-dynamic
```
Stop with <kbd>Ctrl+c</kbd>

Run `mpd-dynamic -h` for the full list of options. `--host` and `--port` override the
`[mpd]` settings from the config file without editing it, and `--config` points to an
alternate config file:
```
mpd-dynamic --host 192.168.1.10 --port 6600
mpd-dynamic --config /path/to/mpd_dynamicrc
```

## Acknowledgement

Mainly inspired by https://github.com/bboggess/mpdynamic
