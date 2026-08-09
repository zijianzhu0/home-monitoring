#include <cstdlib>
#include <iostream>
#include <string>

#include <mqtt/async_client.h>

int main(int argc, char* argv[]) {
    const std::string broker = argc > 1 ? argv[1] : "tcp://localhost:1883";
    const std::string topic = argc > 2 ? argv[2] : "demo/greeting";
    const std::string payload = argc > 3 ? argv[3] : "Hello from C++";

    try {
        mqtt::async_client client(broker, "cpp-publisher");
        mqtt::connect_options options;
        options.set_clean_session(true);

        client.connect(options)->wait();
        auto message = mqtt::make_message(topic, payload);
        message->set_qos(1); // At least once delivery.
        client.publish(message)->wait();
        client.disconnect()->wait();

        std::cout << "Published to " << topic << ": " << payload << '\n';
        return EXIT_SUCCESS;
    } catch (const mqtt::exception& error) {
        std::cerr << "MQTT error: " << error.what() << '\n';
        return EXIT_FAILURE;
    }
}
