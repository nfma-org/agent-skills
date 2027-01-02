use ratebook_outbound_config_file::parse;

#[test]
fn parses_a_valid_file() {
    let text = "base_url = \"https://rates.example.com\"\ntimeout_seconds = 5\nsupported_currencies = [\"EUR\", \"USD\"]\nkeychain_service = \"ratebook\"\n";
    assert!(parse(text).is_ok());
}

#[test]
fn rejects_plain_http() {
    let text = "base_url = \"http://rates.example.com\"\ntimeout_seconds = 5\nsupported_currencies = [\"EUR\"]\nkeychain_service = \"ratebook\"\n";
    assert!(parse(text).is_err());
}
