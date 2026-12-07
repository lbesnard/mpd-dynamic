#!/usr/bin/env python
import argparse
import mpd
import spotipy
import os
import random
import re
import socket
import sys
import time

import requests

import logging
logging.basicConfig(format='%(asctime)s %(message)s', level=logging.INFO)

from appdirs import user_config_dir
import configparser

cfg_file = os.path.join(user_config_dir(), "mpd_dynamicrc")
config = configparser.ConfigParser()
config.read([cfg_file])

# ListenBrainz Labs (free, no API key) provides similar artists keyed by
# MusicBrainz artist id; MusicBrainz is used to resolve artist names to ids.
LB_SIMILAR_URL = "https://labs.api.listenbrainz.org/similar-artists/json"
LB_ALGORITHM = ("session_based_days_9000_session_300_contribution_5_"
                "threshold_15_limit_50_skip_30")
MB_SEARCH_URL = "https://musicbrainz.org/ws/2/artist/"
MB_MIN_SCORE = 90
HTTP_TIMEOUT = 15
USER_AGENT = "mpd-dynamic/9999 (https://github.com/lbesnard/mpd-dynamic)"

THRESHOLD = 10
EXTEND_LIMIT = 3
if "playlist" in config:
    THRESHOLD = config["playlist"].getint("threshold", THRESHOLD)
    EXTEND_LIMIT = config["playlist"].getint("extend", EXTEND_LIMIT)

LOOKUP_WINDOW = EXTEND_LIMIT*10
if "spotify" in config:
    LOOKUP_WINDOW = config["spotify"].getint("limit", LOOKUP_WINDOW)


class ArtistBlacklist(set):
    def __init__(self):
        self.filename = os.path.join(user_config_dir(), "mpd_dynamic-blacklist.txt")
        self.reload()

    def __contains__(self, track):
        return super().__contains__(track.artist)

    def reload(self):
        self.clear()
        try:
            with open(self.filename) as fp:
                self.update([l.strip() for l in fp])
        except FileNotFoundError:
            pass

class Track(object):
    def __init__(self, title, artist, album, id=None, artist_mbid=None):
        self.title = title
        self.artist = artist
        self.album = album
        self.id = id
        self.artist_mbid = artist_mbid
        self.suggested_by = None

    def __str__(self):
        extra = f" [suggested by {self.suggested_by}]" \
                    if self.suggested_by else ""
        return f"{self.artist} - {self.title} ({self.album}){extra}"
    def __repr__(self):
        return f"{self.artist} - {self.title} ({self.album})"

    @classmethod
    def from_spotify(celf, track):
        return celf(track["name"],
                track["artists"][0]["name"],
                track["album"]["name"], track["id"])
    @classmethod
    def from_mpd(celf, track):
        mbid = track.get("musicbrainz_artistid")
        if isinstance(mbid, list):  # several artists: take the first
            mbid = mbid[0] if mbid else None
        return celf(track["title"], track["artist"], track.get("album"),
                    track["file"], artist_mbid=mbid)

class MPDProxy(object):
    def __init__(self):
        self.connect()

    def connect(self):
        self.mpd = mpd.MPDClient()
        self.mpd.timeout = 10
        self.mpd.idletimeout = None
        host = "localhost"
        port = 6600
        password = None
        if "mpd" in config:
            host = config["mpd"].get("host", host)
            port = config["mpd"].getint("port", port)
            password = config["mpd"].get("password", "")
        self.mpd.connect(host, port)
        if password:
            self.mpd.password(password)

    def __del__(self):
        try:
            self.mpd.close()
            self.mpd.disconnect()
        except mpd.base.ConnectionError:
            pass

    def auto_retry(func):
        def do(self, *args, **kwargs):
            try:
                return func(self, *args, **kwargs)
            except (socket.timeout, mpd.base.ConnectionError):
                logging.warning("MPD connection lost or timed out, reconnecting")
                self.connect()
                return func(self, *args, **kwargs)
        return do

    @auto_retry
    def currentsong(self):
        track = self.mpd.currentsong()
        if track:
            return Track.from_mpd(track)

    @auto_retry
    def count_songs_remaining(self):
        """
        Calculates the number of songs remanining on current playlist
        """
        status = self.mpd.status()
        try:
            i = int(status.get('song', 0))
        except ValueError:
            return THRESHOLD # wait
        return int(status['playlistlength']) - i

    def add_track(self, track):
        logging.info(f"Adding {track}")
        self.mpd.add(track.id)

    @auto_retry
    def matching_track(self, track):
        matches = self.mpd.search("title", track.title, "artist", track.artist)
        matches = list(map(Track.from_mpd, matches))
        if matches:
            matches0 = [t for t in matches if t.album == track.album]
            if matches0:
                matches = matches0
            return random.choice(matches)

    @auto_retry
    def random_track(self, artist):
        matches = self.mpd.search("artist", artist)
        if matches:
            return Track.from_mpd(random.choice(matches))

class UnboundedHistory(set):
    def _view_track(self, track):
        return (track.artist, track.title)
    def add_track(self, track):
        self.add(self._view_track(track))
    def has_track(self, track):
        return self._view_track(track) in self

class SpotifyRecommendations(object):
    def __init__(self, history, blacklist):
        SPOTIFY_ID = config["spotify"]["id"]
        SPOTIFY_SECRET = config["spotify"]["secret"]
        creds = spotipy.SpotifyClientCredentials(SPOTIFY_ID, SPOTIFY_SECRET)
        self.spotify = spotipy.Spotify(client_credentials_manager=creds)
        self.history = history
        self.blacklist = blacklist
        self.market = config["spotify"].get("market")

    def resolve(self, track):
        artist = track.artist.replace("-"," ")
        title = track.title.replace("-"," ")
        simple_title = re.sub(r"\(.*\)", "", title).strip()
        queries = [f"artist:\"{artist}\" {title}",
                f"{artist} {title}"]
        if simple_title != title:
            queries.append(f"{artist} {simple_title}")
        for query in queries:
            results = self.spotify.search(q=query, type='track', limit=1,
                        market=self.market)
            results = results['tracks']['items']
            if results:
                break
        if not results:
            logging.warning(f"No spotify track for {track} (query was: {query})")
            return
        logging.debug(f"{track} is {results[0]}")
        return results[0]['id']

    def similar(self, tracks, lib, limit=EXTEND_LIMIT):
        ids = [i for i in map(self.resolve, tracks) if i]
        if not ids:
            return []
        recs = self.spotify.recommendations(seed_tracks=ids,
                    limit=LOOKUP_WINDOW)['tracks']
        recs = list(map(Track.from_spotify, recs))
        random.shuffle(recs)

        selected = []

        def valid_pick(t):
            return not self.history.has_track(t)\
                    and not t in self.blacklist

        def pick(track, mtrack):
            mtrack.suggested_by = "Spotify"
            selected.append(mtrack)
            #self.history.add(track.id) # .insert(0, track.id)
            self.history.add_track(track)
            return len(selected) == limit

        # 1. prefer new specific tracks
        for track in recs:
            mtrack = lib.matching_track(track)
            if mtrack and valid_pick(mtrack):
                if pick(track, mtrack):
                    break
            else:
                logging.info(f"No local track for {track}")
        if selected:
            return selected

        logging.info(f"No local tracks matching recommendations for {tracks}, falling back to artists")

        # 2. fallback to artists
        for track in recs:
            mtrack = lib.random_track(track.artist)
            if mtrack and valid_pick(mtrack):
                if pick(track, mtrack):
                    break

        if not selected:
            logging.warning(f"No local match for recommendations for {tracks}")

        return selected

class ListenBrainzRecommendations(object):
    """Similar-artist recommendations from ListenBrainz Labs, matched against
    the local MPD library. Replaces the former LastFM feed (LastFM now
    requires a Pro subscription for artist.getSimilar)."""

    def __init__(self, history, blacklist):
        self.history = history
        self.blacklist = blacklist
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self._mbid_cache = {}      # artist name -> mbid (or None)
        self._similar_cache = {}   # mbid -> [artist names]
        self._last_mb_call = 0.0

    def _artist_mbid(self, track):
        if track.artist_mbid:
            return track.artist_mbid
        if track.artist in self._mbid_cache:
            return self._mbid_cache[track.artist]
        # MusicBrainz asks for at most 1 request per second
        wait = 1.0 - (time.monotonic() - self._last_mb_call)
        if wait > 0:
            time.sleep(wait)
        self._last_mb_call = time.monotonic()
        name = track.artist.replace("\\", "\\\\").replace('"', '\\"')
        try:
            ret = self.session.get(MB_SEARCH_URL, params={
                "query": f'artist:"{name}"', "fmt": "json", "limit": 1},
                timeout=HTTP_TIMEOUT)
            ret.raise_for_status()
            found = ret.json().get("artists", [])
        except (requests.RequestException, ValueError) as e:
            logging.warning(f"MusicBrainz lookup failed for {track.artist}: {e}")
            return None
        mbid = None
        if found and found[0].get("score", 0) >= MB_MIN_SCORE:
            mbid = found[0]["id"]
        else:
            logging.info(f"No MusicBrainz match for artist {track.artist}")
        self._mbid_cache[track.artist] = mbid
        return mbid

    def _similar_artists(self, mbid):
        if mbid in self._similar_cache:
            return self._similar_cache[mbid]
        try:
            ret = self.session.get(LB_SIMILAR_URL, params={
                "artist_mbids": mbid, "algorithm": LB_ALGORITHM},
                timeout=HTTP_TIMEOUT)
            ret.raise_for_status()
            artists = [d["name"] for d in ret.json()]
        except (requests.RequestException, ValueError, KeyError, TypeError) as e:
            logging.warning(f"ListenBrainz similar-artists failed for {mbid}: {e}")
            return []
        self._similar_cache[mbid] = artists
        return artists

    def similar(self, tracks, lib, limit=EXTEND_LIMIT):
        seed = tracks[0]
        mbid = self._artist_mbid(seed)
        if not mbid:
            return []
        artists = list(self._similar_artists(mbid))
        if not artists:
            logging.warning(f"No similar artists found for {seed.artist}")
            return []
        selected = []
        for _ in range(limit):
            random.shuffle(artists)
            for artist in artists:
                for i in range(5):
                    track = lib.random_track(artist)
                    if not track:
                        logging.info(f"No local artist {artist}")
                        break
                    if track in self.blacklist:
                        continue
                    if not self.history.has_track(track):
                        self.history.add_track(track)
                        track.suggested_by = "ListenBrainz"
                        selected.append(track)
                        if len(selected) == limit:
                            return selected
                        break
        if not selected:
            logging.warning(f"No local match for artists similar to {seed.artist}")
        return selected


def get_probs():
    weight = {"spotify": 2, "lastfm": 1}
    for key in weight:
        if key in config:
            weight[key] = config[key].getfloat("weight", weight[key])
    total = sum(weight.values())
    return {key: val/total for key, val in weight.items()}

def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="mpd-dynamic",
        description="Auto-extend an MPD playlist using ListenBrainz recommendations.",
        epilog=f"Most settings (MPD host/port/password, Spotify credentials, "
               f"LastFM/Spotify weights, playlist threshold, ...) are read from "
               f"the config file, default: {cfg_file}. See README.md for its format.")
    parser.add_argument("--config", metavar="PATH", default=cfg_file,
        help=f"path to config file (default: {cfg_file})")
    parser.add_argument("--host", help="MPD host, overrides [mpd] host in the config file")
    parser.add_argument("--port", type=int, help="MPD port, overrides [mpd] port in the config file")
    return parser.parse_args(argv)

def main(argv=None):
    global config, THRESHOLD, EXTEND_LIMIT, LOOKUP_WINDOW

    args = parse_args(argv)

    if args.config != cfg_file:
        config = configparser.ConfigParser()
        config.read([args.config])
        if "playlist" in config:
            THRESHOLD = config["playlist"].getint("threshold", THRESHOLD)
            EXTEND_LIMIT = config["playlist"].getint("extend", EXTEND_LIMIT)
        if "spotify" in config:
            LOOKUP_WINDOW = config["spotify"].getint("limit", LOOKUP_WINDOW)

    if args.host or args.port:
        if "mpd" not in config:
            config["mpd"] = {}
        if args.host:
            config["mpd"]["host"] = args.host
        if args.port:
            config["mpd"]["port"] = str(args.port)

    random.seed()
    try:
        lib = MPDProxy()
    except (OSError, mpd.base.ConnectionError) as e:
        host = config["mpd"].get("host", "localhost") if "mpd" in config else "localhost"
        port = config["mpd"].get("port", "6600") if "mpd" in config else "6600"
        logging.error(f"Could not connect to MPD at {host}:{port}: {e}")
        logging.error(f"Check the [mpd] host/port/password settings in {args.config} "
                       "(or pass --host/--port), and make sure MPD is running there.")
        sys.exit(1)
    blacklist = ArtistBlacklist()
    hist = UnboundedHistory()
    for track in lib.mpd.playlistinfo():
        hist.add_track(Track.from_mpd(track))
    #feed1 = SpotifyRecommendations(hist, blacklist)
    feed2 = ListenBrainzRecommendations(hist, blacklist)
    probs = get_probs()
    try:
        while True:
            remaining = lib.count_songs_remaining()
            current = lib.currentsong()
            if remaining < THRESHOLD and current is not None:
                tracks = [current]
                extend_by = max(THRESHOLD-remaining, EXTEND_LIMIT)
                blacklist.reload()
                selected = []
                #limit = round(extend_by * probs["spotify"] + 0.5)
                #if limit > 0:
                #    selected = feed1.similar(tracks, lib, limit=limit)
                limit = extend_by-len(selected)
                if limit > 0:
                    selected += feed2.similar(tracks, lib, limit=limit)
                random.shuffle(selected)
                for track in selected:
                    lib.add_track(track)
            try:
                lib.mpd.idle('playlist', 'player')
            except mpd.base.ConnectionError:
                pass
    except KeyboardInterrupt:
        pass

if __name__ == '__main__':
    main()
