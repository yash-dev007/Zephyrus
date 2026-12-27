from services.search.ranking import rank_search_results


def test_news_queries_prefer_news_sources_over_sports_and_social_results():
    results = [
        {
            "title": "Chicago Stars fire GM Richard Feuz",
            "url": "https://www.reuters.com/sports/soccer/chicago-stars-fire-gm-richard-feuz--flm-2026-05-27/",
            "snippet": "The Chicago Stars fired their general manager.",
        },
        {
            "title": "United States Eliminates Canada In Quarterfinals",
            "url": "https://sports.yahoo.com/articles/united-states-vs-canada-live-updates-170747222.html",
            "snippet": "United States eliminated Canada in hockey.",
        },
        {
            "title": "Canada - AP News",
            "url": "https://apnews.com/hub/canada",
            "snippet": "Stay up to date on the latest Canada news coverage from AP News.",
        },
        {
            "title": "CBC News - Canada",
            "url": "https://www.cbc.ca/news/canada",
            "snippet": "Your source for Canadian news in English.",
        },
        {
            "title": "CTV News - Canada",
            "url": "https://www.ctvnews.ca/canada",
            "snippet": "Latest news, travel, politics, money, jobs and more.",
        },
    ]

    ranked = rank_search_results("Canada news today", results)
    top_urls = [item["url"] for item in ranked[:3]]

    assert "https://apnews.com/hub/canada" in top_urls
    assert "https://www.cbc.ca/news/canada" in top_urls
    assert "https://www.ctvnews.ca/canada" in top_urls
    assert ranked[-1]["url"].startswith("https://sports.yahoo.com/")


def test_news_diversifies_publishers_and_keeps_named_agency():
    rows = [
        {"title": "Space agency launch news", "url": f"https://www.bbc.com/{n}"}
        for n in range(4)
    ] + [
        {"title": "Agency launch news", "url": "https://www.agency.gov/news"},
        {"title": "Space launch", "url": "https://example.org/space"},
    ]
    ranked = rank_search_results("Space agency launch news", rows)
    assert len({row["url"].split("/")[2] for row in ranked[:3]}) == 3
    assert ranked[0]["url"] == "https://www.agency.gov/news"


def test_project_sources_beat_keyword_heavy_discussions():
    docs = {"title": "cargo-build", "url": "https://doc.rust-lang.org/cargo/commands/cargo-build.html"}
    forum = {"title": "Rust cargo build error", "url": "https://users.rust-lang.org/t/error"}
    assert rank_search_results("Rust cargo build documentation", [docs, forum])[0] == docs
    release = {"title": "Node.js downloads", "url": "https://nodejs.org/en/download"}
    tutorial = {"title": "How to update Node.js to the latest version", "url": "https://blog.example"}
    assert rank_search_results("latest Node.js LTS version", [tutorial, release])[0] == release


def test_weather_location_beats_generic_publisher_authority():
    unrelated = {"title": "Canada Weather Today", "url": "https://www.ctvnews.ca/weather"}
    local = {"title": "Mumbai Weather Today", "url": "https://forecast.example/mumbai"}
    assert rank_search_results("Mumbai weather today", [unrelated, local])[0] == local
