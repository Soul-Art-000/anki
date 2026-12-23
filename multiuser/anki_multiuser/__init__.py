# Copyright: Anki Software, LLC and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Multi-user web server built on top of Anki's own engine."""

# Must come before other anki imports, which are circular otherwise.
import anki.collection  # noqa: F401
