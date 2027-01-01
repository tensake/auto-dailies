from collections import Counter
from dataclasses import replace

from selenium.common.exceptions import WebDriverException
from selenium.webdriver.remote.webelement import WebElement
from selenium.webdriver.support.ui import WebDriverWait

from src.logger import prsuccess, prwarn
from src.config import CONFIG
from src.models import Balance, InventoryItem, Profile
from src.common import random_sleep, get_swal, parse_num, \
    click_el, handle_exceptions, parse_img, parse_text, \
    wait_for, find, parse_attr, parse_currency
from src.constants import PROFILE_URL, IGNORE_ITEMS, StateSelectors, \
    ProfileSelectors, InventorySelectors, Condition, CurrencyType

def get_profile_balance(driver) -> Balance:
    """Get user's gold and coins. """
    wait = WebDriverWait(driver, CONFIG.wait_timeout)
    if driver.current_url != PROFILE_URL:
        driver.get(PROFILE_URL)

    def amount(selector):
        el = wait.until(Condition.VISIBLE(selector))
        return int("".join(el.text.split()))

    return Balance(gold=amount(StateSelectors.GOLD), coins=amount(StateSelectors.COINS))

def _read_item(box: WebElement) -> InventoryItem:
    """Read item from inventory and return its InventoryItem. """
    name = parse_text(find(box, InventorySelectors.NAME))
    price = parse_text(find(box, InventorySelectors.PRICE))
    currency = parse_attr(find(box, InventorySelectors.CURRENCY_TYPE))

    # Handle partial price like '1 000'
    digits = "".join(price.split()) if price else ""
    return InventoryItem(
        name=name or "",
        image=parse_img(find(box, InventorySelectors.IMAGE)),
        price=int(digits) if digits.isdecimal() else None,
        currency_type=parse_currency(currency) if currency else CurrencyType.UNKNOWN,
    )

def _can_sell(item: InventoryItem) -> bool:
    """Check if this item can be sold according to rules. """
    # Do not sell if selling is disabled in config.
    # Do not sell items without a name or price.
    if not CONFIG.sell_inventory or not item.name or item.price is None or item.price <= 0:
        return False

    # Do not sell ignored items
    if not CONFIG.sell_ignored and any(word in item.name.lower() for word in IGNORE_ITEMS):
        return False

    # Do not sell gold items that are above the threshold
    if item.currency_type is CurrencyType.GOLD:
        return CONFIG.sell_gold and item.price <= CONFIG.sell_gold_price_threshold

    # Sell other coin items
    return item.currency_type is CurrencyType.COIN

def _inventory_rows(driver) -> list[tuple[InventoryItem, WebElement]]:
    """Get all inventory row elements from account inventory. """
    wait = WebDriverWait(driver, CONFIG.wait_timeout)
    if driver.current_url != PROFILE_URL:
        driver.get(PROFILE_URL)

    # Load whole inventory
    wait_for(Condition.VISIBLE, wait, InventorySelectors.ITEM_BOX)
    while more := wait_for(Condition.VISIBLE, wait, InventorySelectors.LOAD_MORE_BUTTON):
        if not click_el(driver, more):
            raise RuntimeError("Could not load the full inventory")
        random_sleep(1)

    # Collect inventory rows
    return [(_read_item(box), box) for box in driver.find_elements(*InventorySelectors.ITEM_BOX)]

def _sell(driver, item: InventoryItem, box: WebElement, button: WebElement) -> bool:
    """Sell item from the inventory while checking if it can be sold. """
    # Recycled rows can still be valid WebElements while showing a different item.
    # Never retry a sale click on a cached element.
    try:
        # Check if item matches data that was passed and check if item can be sold
        if _read_item(box) != item or not _can_sell(item):
            return False

        # Check if sell button still is valid and matches
        if find(box, InventorySelectors.SELL_BUTTON) != button:
            return False

        # Don't retry sell button
        button.click()
        return get_swal(driver).click_confirm()
    except WebDriverException as exc:
        prwarn(f"Could not confirm sale of {item.name}: {exc}")
        return False

def _counts(rows):
    """Count items from inventory rows. """
    return Counter(
        (item.name, item.price, item.currency_type)
        for item, _ in rows
    )

def _read_and_sell(driver, *, sell: bool) -> tuple[Balance, list[InventoryItem]]:
    """Read the wallet and inventory, optionally selling items. """
    rows = _inventory_rows(driver)
    balance = get_profile_balance(driver)
    sold = []

    while sell and CONFIG.sell_inventory:
        # Find the first eligible item with a sell button in the current inventory
        for item, box in rows:
            if _can_sell(item) and (button := find(box, InventorySelectors.SELL_BUTTON)):
                break
        else:
            # Stop when there are no more items to sell
            break

        # Calculate the expected inventory and wallet after selling one copy
        assert item.price is not None  # Guaranteed by _can_sell.
        expected = _counts(rows)
        expected[item.name, item.price, item.currency_type] -= 1
        wallet = replace(balance)
        if item.currency_type is CurrencyType.GOLD:
            wallet.gold += item.price
        else:
            wallet.coins += item.price

        confirmed = _sell(driver, item, box, button)
        random_sleep(2, 1)

        # Reload even if confirmation failed. The server may have processed the sale.
        driver.refresh()
        rows = _inventory_rows(driver)
        balance = get_profile_balance(driver)

        # Stop selling if confirmation failed or the wallet or inventory differs from what we expected
        actual = _counts(rows)
        if not confirmed or balance != wallet or actual != expected:
            prwarn(f"Unverified sale of {item.name} for {item.price} {item.currency_type}. "
                   f"Confirmed={confirmed}, expected {wallet}, got {balance}. "
                   f"Missing={dict(expected - actual)}, unexpected={dict(actual - expected)}. "
                   "Stopping auto-sell for this account.")
            break

        # Only record verified sales
        sold.append(replace(item, sold=True))
        prsuccess(f"Successfully sold {item.name} for {item.price} {item.currency_type}")

    # Keep sold items for notifications. Inventory totals only include unsold items.
    return balance, [item for item, _ in rows] + sold

@handle_exceptions()
def run_profile(driver, initial: bool = False) -> Profile | None:
    """Get user's profile information. """
    wait = WebDriverWait(driver, CONFIG.wait_timeout)
    if driver.current_url != PROFILE_URL:
        driver.get(PROFILE_URL)

    box = wait_for(Condition.VISIBLE, wait, ProfileSelectors.PANEL_BOX)
    if box:
        # Get profile data
        id_el = find(box, ProfileSelectors.ID)
        if id_el is None:
            raise Exception("ID not found")
        id = id_el.text.split("ID")[-1].strip()
        avatar_url = parse_img(find(box, ProfileSelectors.AVATAR))
        username = parse_text(find(box, ProfileSelectors.USERNAME))
        rice = parse_num(find(box, ProfileSelectors.RICE))
        verified_el = find(box, ProfileSelectors.IS_VERIFIED)
        is_verified = "true" in parse_attr(verified_el) if verified_el else None

        # Keep the opening wallet and inventory as one read-only baseline.
        balance, inventory = _read_and_sell(driver, sell=not initial)

        return Profile(
            id=id,
            avatar_url=avatar_url,
            username=username,
            rice=rice,
            is_verified=is_verified,
            balance=balance,
            inventory=inventory,
        )
