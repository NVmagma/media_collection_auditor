"""Plain-language causes for a skipped season check, chosen from a fixed list.

Only the app's own constant error messages are recognised. Anything else stays unclassified, and no
message text, path or exception detail is ever stored or shown.
"""
CAUSES = {
    'sonarr_unverified': 'Sonarr could not confirm this show. Check it is monitored in Sonarr and its path matches the '
                         'folder, and that the season monitoring change was accepted.',
    'jellyfin_unverified': 'Jellyfin could not confirm this show or its tags. Run a Jellyfin library scan and check '
                           'the show is listed once.',
    'changed_during_check': 'Something changed while the scan was checking this show (files, settings or tags). It '
                            'will be checked again on the next scan.',
    'season_in_both': 'A season exists in both the show folder and season Holding. Move or remove one copy by hand.',
    'staged_mismatch': 'The staged seasons in Holding do not match the saved records. Look at Untracked folders in '
                       'season Holding on Library.',
    'unreadable_layout': 'The show folder layout is not one the auditor will touch: symlinks, loose video files, '
                         'season folders it cannot tell apart, or files it cannot classify.',
    'destination_occupied': 'The destination folder already exists or could not be checked, so nothing was moved.',
    'settings_unsafe': 'TV folders or settings do not allow season moves (TV disabled, stage folders not distinct, or '
                       'season Holding not separate).',
    'deletion_check': 'A safety check before deleting the staged season failed, so nothing was deleted.',
}

_GROUPS = {
    'sonarr_unverified': ('Sonarr show path could not be verified', 'Sonarr season monitoring unavailable',
                          'Sonarr did not verify unmonitoring', 'Sonarr did not verify final monitoring',
                          'Sonarr monitoring changed'),
    'jellyfin_unverified': ('Jellyfin show or tag coverage could not be verified',),
    'changed_during_check': ('Season review inputs changed', 'Show changed during review', 'Show folder changed',
                             'Show binding changed before season move', 'Selected season changed before move',
                             'Season settings changed during scan', 'Season identity changed',
                             'Season parent changed', 'Season contents changed', 'Season policy changed',
                             'Season policy changed before rename'),
    'season_in_both': ('Season is present in both active and Holding folders',),
    'staged_mismatch': ('Tracked staged seasons are missing', 'Untracked or missing staged seasons',
                        'Tracked staged season identity changed', 'Season tracking unavailable',
                        'Season tracking requires review', 'Staged season identity or monitoring changed'),
    'unreadable_layout': ('Show path is not a directory', 'An exact, active show folder is required',
                          'Show inventory limit exceeded', 'Show contains a symlink', 'Show has loose video files',
                          'Season folders could not be identified uniquely',
                          'Season contains unclassified files'),
    'destination_occupied': ('Season destination is occupied or could not be verified',),
    'settings_unsafe': ('TV scanning disabled', 'Distinct TV stage paths required',
                        'Season Holding must be separate from whole-title stages',
                        'Dedicated and distinct show directories required',
                        'State must be outside the media directories'),
    'deletion_check': ('Season deletion cannot cross a nested mount', 'Unsupported or excessive season contents',
                       'Season deletion is not eligible', 'Season deletion binding changed', 'Staged season replaced',
                       'Staged media changed or safe deletion is unavailable', 'Season deletion review changed',
                       'Staged show folder changed', 'Season deletion authorization or contents changed',
                       'Isolated season changed'),
}
MESSAGES = {message: cause for cause, messages in _GROUPS.items() for message in messages}


def cause_for(error):
    """A key of CAUSES for a recognised constant message, else None."""
    if isinstance(error, BaseException) and len(error.args) >= 1 and isinstance(error.args[0], str):
        return MESSAGES.get(error.args[0])
    return None
