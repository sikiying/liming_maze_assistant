"""Shared preference for the final team portrait check."""
from shared_toggle_settings import SharedToggleSettings


class SharedTeamPortraitSettings(SharedToggleSettings):
    def __init__(self, root):
        super().__init__(root, 'team_portrait', '编队头像校验', default=False)
