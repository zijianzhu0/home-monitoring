#include <atomic>
#include <chrono>
#include <csignal>
#include <cstdlib>
#include <iostream>
#include <string>
#include <thread>

#include <mqtt/async_client.h>

namespace {
std::atomic<bool>* g_running = nullptr;

void handle_shutdown_signal(int) {
    if (g_running != nullptr) {
        g_running->store(false);
    }
}
}  // namespace

class callback final : public virtual mqtt::callback {
public:
    void message_arrived(mqtt::const_message_ptr message) override {
        std::cout << message->get_topic() << ": " << message->to_string() << '\n';
    }
};

int main(int argc, char* argv[]) {
    const std::string broker = argc > 1 ? argv[1] : "tcp://localhost:1883";
    const std::string topic = argc > 2 ? argv[2] : "demo/greeting";

    try {
        std::atomic<bool> running{true};
        g_running = &running;
        std::signal(SIGINT, handle_shutdown_signal);
        std::signal(SIGTERM, handle_shutdown_signal);

        mqtt::async_client client(broker, "cpp-subscriber");
        callback receiver;
        client.set_callback(receiver);

        mqtt::connect_options options;
        options.set_clean_session(true);
        client.connect(options)->wait();
        client.subscribe(topic, 1)->wait();

        std::cout << "Listening on " << topic << " (Ctrl-C to stop)\n";
        while (running.load()) {
            std::this_thread::sleep_for(std::chrono::seconds(1));
        }

        client.disconnect()->wait();
        return EXIT_SUCCESS;
    } catch (const mqtt::exception& error) {
        std::cerr << "MQTT error: " << error.what() << '\n';
        return EXIT_FAILURE;
    }
}
