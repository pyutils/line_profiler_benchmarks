# History

* `runs/<machine>/...json` holds immutable raw measurements from this suite.
* `reported/` holds external, source-linked historical claims. Those are never
  loaded by `compare` or selected as regression baselines.
* Do not edit measurements to hide failed cases. Append a replacement run with
  its own ID. Commit the JSON files to preserve provenance.
* `sandbox-demo` is an illustrative comparison of real builds from the supplied
  source archive. It is a shared virtual machine, not a reference lab host.
  Do not compare results from a workstation against this host.
