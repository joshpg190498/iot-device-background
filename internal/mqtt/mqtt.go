package mqtt

import (
	"crypto/tls"
	"crypto/x509"
	"fmt"
	"io/ioutil"
	"log"
	"os"
	"path/filepath"
	"strconv"
	"sync"
	"time"

	mqtt "github.com/eclipse/paho.mqtt.golang"
)

var (
	client         mqtt.Client
	opts           *mqtt.ClientOptions
	isConnected    bool
	connectionLock sync.Mutex
	connectOnce    sync.Once

	Connected = make(chan struct{})

	onConnectCallback func()
)

func SetOnConnectCallback(f func()) {
	onConnectCallback = f
}

func IsConnected() bool {
	connectionLock.Lock()
	defer connectionLock.Unlock()
	return isConnected
}

func ConnectClient(MQTTBroker string, MQTTClientID string, MQTTSubTopics []string, CertsDir string, handleMessage func(topic string, message []byte)) {

	if MQTTSubTopics == nil {
		MQTTSubTopics = []string{}
	}

	onMessageReceived := func(client mqtt.Client, message mqtt.Message) {
		handleMessage(message.Topic(), message.Payload())
	}

	onConnectionLost := func(client mqtt.Client, err error) {
		connectionLock.Lock()
		isConnected = false
		connectionLock.Unlock()
		log.Println("Conexión perdida:", err)
	}

	onConnect := func(client mqtt.Client) {
		connectionLock.Lock()
		isConnected = true
		connectionLock.Unlock()
		log.Printf("Conexión al broker %s con client-id %s\n", MQTTBroker, MQTTClientID)
		for _, MQTTSubTopic := range MQTTSubTopics {
			if token := client.Subscribe(MQTTSubTopic, 1, onMessageReceived); token.Wait() && token.Error() != nil {
				log.Printf("Error al suscribirse a %s: %v\n", MQTTSubTopic, token.Error())
			} else {
				log.Printf("Suscrito al tópico %s\n", MQTTSubTopic)
			}
		}

		connectOnce.Do(func() { close(Connected) })

		if onConnectCallback != nil {
			go onConnectCallback()
		}
	}

	caFile, certFile, keyFile, err := getCertPaths(CertsDir)
	if err != nil {
		log.Fatalf("Error encontrando certificados: %v", err)
	}

	caCertPool := x509.NewCertPool()
	caCert, err := ioutil.ReadFile(caFile)
	if err != nil {
		log.Fatalf("Error cargando certificado CA: %v", err)
	}
	caCertPool.AppendCertsFromPEM(caCert)

	cert, err := tls.LoadX509KeyPair(certFile, keyFile)
	if err != nil {
		log.Fatalf("Error cargando certificado y clave: %v", err)
	}

	cert.Leaf, err = x509.ParseCertificate(cert.Certificate[0])
	if err != nil {
		log.Fatalf("Error: %v", err)
	}

	tlsConfig := &tls.Config{
		Certificates:       []tls.Certificate{cert},
		RootCAs:            caCertPool,
		InsecureSkipVerify: true,
		ClientCAs:          nil,
		ClientAuth:         tls.NoClientCert,
	}

	opts = mqtt.NewClientOptions().
		AddBroker(MQTTBroker).
		SetClientID(MQTTClientID).
		SetConnectionLostHandler(onConnectionLost).
		SetOnConnectHandler(onConnect).
		SetAutoReconnect(true).
		SetMaxReconnectInterval(reconnectInterval()).
		SetConnectRetry(true).
		SetConnectRetryInterval(reconnectInterval()).
		SetConnectTimeout(10 * time.Second).
		SetReconnectingHandler(func(mqtt.Client, *mqtt.ClientOptions) {
			log.Printf("Reintentando conexión con %s (cada %s como máximo)\n", MQTTBroker, reconnectInterval())
		}).
		SetTLSConfig(tlsConfig)

	client = mqtt.NewClient(opts)
	if token := client.Connect(); token.Wait() && token.Error() != nil {
		log.Println("Error al conectar:", token.Error())
	}
}

func reconnectInterval() time.Duration {
	if v, err := strconv.Atoi(os.Getenv("MQTT_RECONNECT_S")); err == nil && v > 0 {
		return time.Duration(v) * time.Second
	}
	return 5 * time.Second
}

func PublishData(topic string, data string) bool {
	connectionLock.Lock()
	defer connectionLock.Unlock()

	if client == nil || !isConnected {
		log.Println("El cliente MQTT no está conectado.")
		return false
	}

	token := client.Publish(topic, 0, false, data)
	token.Wait()
	if token.Error() != nil {
		log.Printf("Error al publicar en el tópico %s: %v\n", topic, token.Error())
		return false
	}
	return true
}

func getCertPaths(CertsDir string) (caPath, clientCertPath, clientKeyPath string, err error) {

	caPath = filepath.Join(CertsDir, "ca-crt.pem")
	clientCertPath = filepath.Join(CertsDir, "client-crt.pem")
	clientKeyPath = filepath.Join(CertsDir, "client-key.pem")

	if _, err := os.Stat(caPath); err != nil {
		return "", "", "", fmt.Errorf("error: CA certificate file not found: %v", err)
	}
	if _, err := os.Stat(clientCertPath); err != nil {
		return "", "", "", fmt.Errorf("error: client certificate file not found: %v", err)
	}
	if _, err := os.Stat(clientKeyPath); err != nil {
		return "", "", "", fmt.Errorf("error: client key file not found: %v", err)
	}

	return caPath, clientCertPath, clientKeyPath, nil
}
