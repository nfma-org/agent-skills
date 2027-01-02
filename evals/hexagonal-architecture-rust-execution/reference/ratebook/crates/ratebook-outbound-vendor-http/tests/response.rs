use ratebook_domain::Currency;
use ratebook_outbound_vendor_http::RateResponseDto;

#[test]
fn accepts_only_the_requested_pair_and_a_valid_rate() {
    let eur = Currency::new("EUR").expect("valid currency");
    let usd = Currency::new("USD").expect("valid currency");
    let response = |from: &str, to: &str, rate| RateResponseDto {
        from: from.into(),
        to: to.into(),
        rate,
    };
    let rate = response("EUR", "USD", 1.25).into_rate(eur, usd).expect("valid response");
    assert_eq!(rate.value(), 1.25);
    assert!(response("JPY", "USD", 1.25).into_rate(eur, usd).is_err());
    assert!(response("EUR", "JPY", 1.25).into_rate(eur, usd).is_err());
    for invalid in [0.0, -1.0, f64::INFINITY, f64::NAN] {
        assert!(response("EUR", "USD", invalid).into_rate(eur, usd).is_err());
    }
}
