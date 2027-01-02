use proptest::prelude::*;
use ratebook_domain::{Amount, Currency, Rate};

proptest! {
    #[test]
    fn currency_accepts_exactly_three_uppercase_letters(code in "\\PC{0,5}") {
        let valid = code.len() == 3 && code.bytes().all(|byte| byte.is_ascii_uppercase());
        prop_assert_eq!(Currency::new(&code).is_ok(), valid);
    }

    #[test]
    fn rate_rejects_non_positive(value in -1.0e9_f64..=0.0) {
        prop_assert!(Rate::new(value).is_err());
    }

    #[test]
    fn amount_accepts_non_negative_finite(value in 0.0_f64..1.0e12) {
        prop_assert!(Amount::new(value).is_ok());
    }
}
