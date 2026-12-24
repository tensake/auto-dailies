from src.browser import create_driver, load_cookies, save_cookies
from src.logger import prinfo, prerror, prsuccess, Notifications, Db
from src.actions.checkin import run_daily_checkin
from src.actions.giveaway import run_giveaway
from src.actions.case import run_cases
from src.actions.profile import run_profile
from src.actions.login import run_login_tg
from src.models import RunResult
from src.common import random_sleep
from src.config import CONFIG
from src.constants import BASE_URL

def get_profile(driver, initial=False):
    res = run_profile(driver, initial=initial)
    if res is None or res.id == '':
        driver.quit()
        return None

    return res

def run_once(cookie_file) -> RunResult:
    """Run specified actions for given pickle file. """
    driver = create_driver()
    if driver.current_url != BASE_URL:
        driver.get(BASE_URL)

    # Inject cookies into browser
    if cookie_file.split("/")[-1] != f"{CONFIG.new_account}.pkl":
        result, error = load_cookies(driver, cookie_file)
        if not result:
            driver.quit()
            return RunResult(False, f"{cookie_file}: {error}")
    else:
        if not run_login_tg(driver):
            driver.quit()
            return RunResult(False, f"{cookie_file}: Failed to log in via Telegram")
        save_cookies(driver, cookie_file)
    driver.refresh()

    # Verify if login was successful
    init_profile = get_profile(driver, initial=True)
    if init_profile is None:
        return RunResult(False, f"{cookie_file}: Failed to get profile information")

    # Run actions
    if CONFIG.checkin:
        checkin = run_daily_checkin(driver)
    if CONFIG.giveaway:
        giveaway = run_giveaway(driver)
    if CONFIG.cases:
        cases = run_cases(driver)

    # Get profile information after actions
    curr_profile = get_profile(driver)
    if curr_profile is None:
        return RunResult(False, f"{cookie_file}: Failed to get profile information")

    # Wait before closing
    if CONFIG.wait_after > 0:
        prinfo(f"Waiting {CONFIG.wait_after} seconds before closing the browser...")
        random_sleep(CONFIG.wait_after, 0)

    # Cleanup
    save_cookies(driver, cookie_file)
    driver.quit()

    return RunResult(
        success=True,
        ip=init_profile,
        p=curr_profile,
        checkin=checkin if CONFIG.checkin else None,
        giveaway=giveaway if CONFIG.giveaway else None,
        cases=cases if CONFIG.cases else None,
    )

def run():
    results: list[RunResult] = []
    db = Db()

    # Iterate over all accounts
    for file in CONFIG.accounts.values():
        prinfo(f"Processing cookie file: {file}")
        res = run_once(file)

        if res.success:
            prsuccess(f"{file} completed successfully.")
        elif res.reason:
            prerror(f"{res.reason}")
        else:
            prerror(f"{file} failed for unknown reason.")

        results.append(res)
        db.insert_run_result(res)

    Notifications(results).send_all()
