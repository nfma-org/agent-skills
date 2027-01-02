use ratebook_fakes::EchoConverter;
use ratebook_inbound_cli::run;

fn args(text: &str) -> Vec<String> {
    text.split_whitespace().map(str::to_owned).collect()
}

#[tokio::test]
async fn converts_through_the_service() {
    assert_eq!(run(&EchoConverter, args("convert 10 eur usd")).await, Ok("10.00 EUR = 10.00 USD".to_owned()));
}

#[tokio::test]
async fn rejects_wrong_shape() {
    assert!(run(&EchoConverter, args("convert 10 eur")).await.is_err());
}

#[tokio::test]
async fn rejects_non_numeric_amount() {
    assert!(run(&EchoConverter, args("convert ten eur usd")).await.is_err());
}
