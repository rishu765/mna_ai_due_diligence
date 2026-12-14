"""Launch the isolated parser without re-executing the preloaded worker module."""

from ma_due_diligence.api.intake_worker import main

if __name__ == "__main__":
    main()
