from fetch import annotate_user, load_pgn


def test_load_pgn_from_file(fixture_dir):
    game = load_pgn(str(fixture_dir / "opera.pgn"))
    assert game.white == "Paul Morphy"
    assert game.black == "Duke Karl / Count Isouard"
    assert game.result == "1-0"
    assert game.eco == "C41"


def test_load_pgn_from_string():
    pgn = '[White "A"]\n[Black "B"]\n[Result "0-1"]\n\n1. e4 e5 2. Nf3 Nc6 0-1'
    game = load_pgn(pgn)
    assert game.white == "A"
    assert game.result == "0-1"


def test_annotate_user_matches_case_insensitive_and_sets_result(fixture_dir):
    game = load_pgn(str(fixture_dir / "opera.pgn"))
    annotate_user(game, "paul morphy")
    assert game.user_color == "white"
    assert game.user_result == "win"


def test_annotate_user_no_match_leaves_none(fixture_dir):
    game = load_pgn(str(fixture_dir / "opera.pgn"))
    annotate_user(game, "someone_else")
    assert game.user_color is None
    assert game.user_result is None
