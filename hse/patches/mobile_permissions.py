from hse.mobile.install import grant_permissions


def execute():
	"""Safety Managers edit Injury_Illness Reports; inspectors (Manufacturing User) read Assets."""
	grant_permissions()
