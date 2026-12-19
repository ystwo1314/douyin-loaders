from core.user_mode_registry import UserModeRegistry
from core.user_modes.post_strategy import PostUserModeStrategy


def test_user_mode_registry_only_exposes_post():
    registry = UserModeRegistry()

    assert registry.get("post") is PostUserModeStrategy
    assert registry.all_modes() == ["post"]
    for removed in ("like", "mix", "music", "collect", "collectmix"):
        assert registry.get(removed) is None
    assert registry.get("unknown") is None
