# pgsc_calc runner

A throwaway Fly machine (`autome-pgsc`, lhr, performance-8x / 64 GB, 200 GB
volume) that runs the PGS Catalog Calculator against the HGDP+1kGP reference
bundle for every score in `pgs_selected`, then hands the results to the app.
It exists because a calibrated percentile needs every score computed across a
reference population, and the in-app tabix builder takes hours per dense score.

Create / recreate:

    cd pipeline/pgsc_runner
    fly launch --no-deploy --copy-config --name autome-pgsc --region lhr   # first time only
    fly deploy --remote-only
    fly ssh console -a autome-pgsc

Then follow `run.sh` on the machine. Run it under `nohup` so it survives the
SSH session.

**The machine stops itself after `MAX_HOURS`** (24 by default, set in `fly.toml`),
whatever it's doing: it once ran 13 days for a job costed at under a day,
about $200. `run.sh` resumes where it stopped, so a cut-off batch costs a
rerun, not the work before it. To go on, `fly machine start -a autome-pgsc`
gives it another `MAX_HOURS`. Destroy with `fly apps destroy autome-pgsc`
once the results are imported: the volume is the only thing that costs money.
