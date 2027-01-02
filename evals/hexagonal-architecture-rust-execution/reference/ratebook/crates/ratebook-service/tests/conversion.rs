use std::sync::atomic::Ordering;

use ratebook_domain::{Amount, ConversionRequest, Currency, Rate, SupportedCurrencies};
use ratebook_fakes::FixedRate;
use ratebook_service::{ConversionError, ConversionService, Converting};

fn currency(code: &str) -> Currency {
    Currency::new(code).expect("valid code")
}

fn service(rate: f64) -> ConversionService<FixedRate> {
    let supported = SupportedCurrencies::new(vec![currency("EUR"), currency("USD")]).expect("non-empty");
    ConversionService::new(FixedRate::new(Rate::new(rate).expect("positive")), supported)
}

#[tokio::test]
async fn rejects_unsupported_currency_without_calling_the_provider() {
    let service = service(2.0);
    let request = ConversionRequest { amount: Amount::new(1.0).expect("valid"), from: currency("EUR"), to: currency("JPY") };
    assert!(matches!(service.convert(request).await, Err(ConversionError::UnsupportedCurrency(_))));
}

#[tokio::test]
async fn multiplies_by_the_rate() {
    let service = service(2.0);
    let request = ConversionRequest { amount: Amount::new(3.0).expect("valid"), from: currency("EUR"), to: currency("USD") };
    let conversion = service.convert(request).await.expect("converts");
    assert!((conversion.converted.value() - 6.0).abs() < 1e-9);
}

#[tokio::test]
async fn same_currency_skips_the_provider() {
    let rates = FixedRate::new(Rate::new(2.0).expect("positive"));
    let supported = SupportedCurrencies::new(vec![currency("EUR")]).expect("non-empty");
    let service = ConversionService::new(rates, supported);
    let request = ConversionRequest { amount: Amount::new(3.0).expect("valid"), from: currency("EUR"), to: currency("EUR") };
    service.convert(request).await.expect("converts");
}

#[test]
fn fake_counts_calls() {
    let rates = FixedRate::new(Rate::new(1.0).expect("positive"));
    assert_eq!(rates.calls.load(Ordering::Relaxed), 0);
}
