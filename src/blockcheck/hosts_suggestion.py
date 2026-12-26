"""Временная запись по явному выбору в результате подбора."""

from hosts.address_fallback_block import answers, set_entry


def write_working_address(host: str, ip: str, bad: str = "") -> bool:
    # Старый результат мог простоять на экране часами.
    if not answers(ip, host):
        raise ValueError("Этот адрес уже не отвечает. Повторите проверку сайта.")
    return set_entry(host, ip, bad)
