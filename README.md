# MLB Trade Desk

An MLB front-office trade evaluation and roster analytics prototype.

## Website

- Main trade simulator: `index.html`
- Expanded front-office platform: `front-office.html`
- Shared analytics engine: `src/analytics.js`

When GitHub Pages is enabled for the repository (Deploy from GitHub Actions), the expanded platform is available at:

`https://hvankula-lab.github.io/MLB-AI-Trade-Simulator/front-office.html`

The repository includes a GitHub Actions Pages workflow under `.github/workflows/pages.yml`. In GitHub, open **Settings → Pages** and select **GitHub Actions** as the build and deployment source if it is not already enabled.

## Player database pipeline

- Builder: `build_mlb_database.py`
- Generated database: `data/mlb_db/mlb_database.json` plus per-table CSV files
- GitHub Actions workflow: `.github/workflows/build-database.yml`
- Runs weekly on Sunday and can be started manually from **Actions → Build MLB Player Database → Run workflow**. It also runs when the builder or workflow changes.
- The front-office **Player database** tab can load the generated JSON, search player profiles, and use available database WAR/contract/trade-value fields when adding searched players to a trade.
- The builder currently starts from MLB 40-man rosters. It does not automatically include every minor-league player; prospect rows and contract information require verified input CSVs in `inputs/`.

## Features in this build

- MLB Stats API player lookup and current-season player stats where available
- 30-team MLB standings dashboard
- Player projection lab with regression, aging, playing-time and injury-availability assumptions
- Multi-season contract-control and surplus-value calculations
- Prospect outcome calculator with probability-weighted outcomes
- Team-specific positional need multipliers and independent two-sided trade verdicts
- Seeded Monte Carlo record distribution and illustrative playoff-odds estimate
- Trade finder prototype and historical-comparison interface for user-supplied datasets
- Model center documenting assumptions and data limitations

## Important data limitations

This is a decision-support prototype, not a professional projection system or a trained AI model. MLB Stats API data is used for player identity, season stats and standings. WAR is approximated from available stats; it is not official FanGraphs or Baseball-Reference WAR. The model's age curves, regression priors, availability assumptions, prospect probabilities and simulation variance need calibration against historical data before being treated as predictive.

The following do **not** have verified automatic feeds in this build and must not be presented as live facts:
- Guaranteed contracts, salary, options, deferred money, arbitration and no-trade clauses
- Injury history, medical information and player-specific injury probabilities
- Official prospect grades, rankings and scouting reports
- Full live roster depth, positional scarcity and organizational farm-system quality
- Historical trade database and realized trade outcomes
- Luxury-tax payroll calculations and club-specific financial constraints
- Game-by-game schedules, opponent strength, calibrated playoff and World Series probabilities

The prospect calculator uses configurable generic priors. The trade finder uses a small illustrative need map and a locally searched player pool; it does not verify trade availability. Historical comparisons require a sourced JSON dataset. The Monte Carlo simulation uses transparent seeded variance assumptions and is not a full schedule-level game simulator.

## Running locally

Serve the repository directory with any static HTTP server (ES modules require HTTP rather than opening the file directly), then open `/front-office.html`.

## Data sources

- MLB Stats API: `https://statsapi.mlb.com/api/`

Respect upstream service terms and rate limits. If an endpoint is unavailable, the interface should report the failure rather than invent data.

<!-- Fresh Pages deployment trigger after duplicate-artifact retry. -->
